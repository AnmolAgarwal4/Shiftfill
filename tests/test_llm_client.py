"""M4: the LLM wrapper — retries, throttling, caching, logging. No network."""

from types import SimpleNamespace

import httpx
import openai
import pytest

from app.agent.events import MemorySink
from app.agent.llm_client import (
    LLMUnavailable,
    OpenAICompatLLM,
    RateLimiter,
    backoff_seconds,
    cache_key,
)
from app.config import Settings


def _resp(content="hi", tool_calls=None):
    msg = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=msg)],
        usage=SimpleNamespace(prompt_tokens=11, completion_tokens=7),
        model="m-served",
    )


def _429(retry_after="2"):
    req = httpx.Request("POST", "https://x/v1/chat/completions")
    r = httpx.Response(429, headers={"retry-after": retry_after}, request=req)
    return openai.RateLimitError("rate limited", response=r, body=None)


class FakeCompletions:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.kwargs = []

    async def create(self, **kw):
        self.kwargs.append(kw)
        o = self.outcomes.pop(0)
        if isinstance(o, Exception):
            raise o
        return o


def make(outcomes, tmp_path=None, **settings):
    comp = FakeCompletions(outcomes)
    client = SimpleNamespace(chat=SimpleNamespace(completions=comp))
    sleeps: list[float] = []

    async def sleep(s):
        sleeps.append(s)

    s = Settings(
        llm_provider="groq",
        llm_max_rpm_per_model=0,
        llm_cache_dir=str(tmp_path or "/nonexistent"),
        **settings,
    )
    llm = OpenAICompatLLM(s, client=client, use_cache=tmp_path is not None, sleep=sleep)
    return llm, comp, sleeps


async def test_logs_tokens_latency_model():
    llm, _, _ = make([_resp("hello")], llm_price_in_per_mtok=1.0, llm_price_out_per_mtok=2.0)
    sink = MemorySink()
    r = await llm.chat(
        task="drafter", step="draft", messages=[{"role": "user", "content": "x"}], sink=sink
    )
    assert r.content == "hello" and (r.tokens_in, r.tokens_out) == (11, 7)
    (ev,) = sink.events
    assert ev["step"] == "draft" and ev["model"] == "m-served" and ev["provider"] == "groq"
    assert ev["est_cost_usd"] == pytest.approx(11e-6 + 14e-6)


async def test_model_per_task():
    llm, comp, _ = make([_resp(), _resp()], llm_model_parser="big", llm_model_classifier="small")
    await llm.chat(task="parser", step="p", messages=[])
    await llm.chat(task="classifier", step="c", messages=[], json_mode=True)
    assert [k["model"] for k in comp.kwargs] == ["big", "small"]
    assert comp.kwargs[1]["response_format"] == {"type": "json_object"}


async def test_429_honours_retry_after_then_succeeds():
    llm, _, sleeps = make([_429("3"), _resp("ok")])
    sink = MemorySink()
    r = await llm.chat(task="parser", step="parse", messages=[], sink=sink)
    assert r.content == "ok"
    assert 3 <= sleeps[0] <= 3.75
    assert [e["step"] for e in sink.events] == ["parse:retry", "parse"]


async def test_gives_up_after_max_retries():
    llm, _, sleeps = make([_429(), _429(), _429()], llm_max_retries=3)
    with pytest.raises(LLMUnavailable, match="gave up after 3"):
        await llm.chat(task="parser", step="parse", messages=[])
    assert len(sleeps) == 2  # no pointless sleep after the last attempt


async def test_400_is_not_retried():
    req = httpx.Request("POST", "https://x")
    err = openai.BadRequestError("bad", response=httpx.Response(400, request=req), body=None)
    llm, comp, _ = make([err, _resp()])
    with pytest.raises(LLMUnavailable):
        await llm.chat(task="parser", step="parse", messages=[])
    assert len(comp.kwargs) == 1


async def test_connection_errors_are_retried():
    err = openai.APIConnectionError(request=httpx.Request("POST", "https://x"))
    llm, _, _ = make([err, _resp("back")])
    assert (await llm.chat(task="parser", step="p", messages=[])).content == "back"


async def test_tool_calls_are_parsed():
    tc = SimpleNamespace(id="c1", function=SimpleNamespace(name="find_visits", arguments="{}"))
    llm, _, _ = make([_resp(None, [tc])])
    r = await llm.chat(task="parser", step="p", messages=[], tools=[{"type": "function"}])
    assert r.tool_calls[0].name == "find_visits"
    assert r.assistant_message()["tool_calls"][0]["function"]["name"] == "find_visits"


async def test_disk_cache_avoids_second_call(tmp_path):
    llm, comp, _ = make([_resp("first")], tmp_path=tmp_path)
    msgs = [{"role": "user", "content": "same"}]
    a = await llm.chat(task="drafter", step="d", messages=msgs)
    b = await llm.chat(task="drafter", step="d", messages=msgs)
    assert (a.content, b.content, b.cached) == ("first", "first", True)
    assert len(comp.kwargs) == 1


def test_cache_key_changes_with_prompt():
    assert cache_key("m", [{"c": 1}], None, False, 0) != cache_key("m", [{"c": 2}], None, False, 0)


def test_backoff():
    assert 5 <= backoff_seconds(0, "5") <= 5.5
    assert 4 <= backoff_seconds(2, None) <= 5.0
    assert backoff_seconds(10, "999") <= 60 + 3


def test_rate_limiter_window():
    now = [0.0]
    rl = RateLimiter(2, clock=lambda: now[0])
    rl._calls["m"] = __import__("collections").deque([0.0, 1.0])
    assert rl.delay_needed("m") == 60
    now[0] = 30.0
    assert rl.delay_needed("m") == 30
    now[0] = 60.5
    assert rl.delay_needed("m") == 0
