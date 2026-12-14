"""The one place every LLM call goes through. See docs/SPEC.md sections 7 and 7d.

Responsibilities:
- one OpenAI-compatible client for any provider (Groq, Ollama, ...): only base_url,
  api_key and model change
- a model per task (parser / classifier / drafter): free-tier limits are per model
- client-side throttle per model (token bucket) so we rarely see a 429
- 429 / transient errors: honour retry-after, jittered backoff, then LLMUnavailable
- log provider, model, tokens, latency and estimated cost for every call
- optional on-disk response cache (evals only)
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

import openai

from app.config import Settings, get_settings

Task = Literal["parser", "classifier", "drafter"]


class LLMUnavailable(Exception):
    """The model could not be reached after retries. Callers must fail safe (escalate)."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON string, validated by the caller with Pydantic


@dataclass
class LLMResult:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    model: str = ""
    provider: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    cached: bool = False

    def assistant_message(self) -> dict[str, Any]:
        """The message to append to the conversation before tool results."""
        msg: dict[str, Any] = {"role": "assistant", "content": self.content or ""}
        if self.tool_calls:
            msg["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.name, "arguments": tc.arguments},
                }
                for tc in self.tool_calls
            ]
        return msg


# Receives one dict per LLM call / agent step; see app/agent/events.py.
EventSink = Callable[[dict[str, Any]], Awaitable[None]]


class LLM(Protocol):
    provider: str

    def model_for(self, task: Task) -> str: ...

    async def chat(
        self,
        *,
        task: Task,
        step: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        temperature: float = 0.0,
        sink: EventSink | None = None,
    ) -> LLMResult: ...


async def emit(
    sink: EventSink | None,
    step: str,
    *,
    input: Any = None,
    output: Any = None,
    result: LLMResult | None = None,
    est_cost_usd: float = 0.0,
) -> None:
    """Send one event to the sink (no-op without a sink)."""
    if sink is None:
        return
    event: dict[str, Any] = {"step": step, "input_json": input, "output_json": output}
    if result is not None:
        event.update(
            model=result.model,
            provider=result.provider,
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
            latency_ms=result.latency_ms,
            est_cost_usd=est_cost_usd,
        )
    await sink(event)


class RateLimiter:
    """Per-key sliding-window limiter: at most `rpm` calls in any 60 seconds."""

    def __init__(self, rpm: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.rpm = rpm
        self.clock = clock
        self._calls: dict[str, deque[float]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def delay_needed(self, key: str) -> float:
        q = self._calls.setdefault(key, deque())
        now = self.clock()
        while q and now - q[0] >= 60:
            q.popleft()
        return 0.0 if len(q) < self.rpm else 60 - (now - q[0])

    async def acquire(self, key: str) -> None:
        if self.rpm <= 0:
            return
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            while (wait := self.delay_needed(key)) > 0:  # noqa: ASYNC110 - timed wait
                await asyncio.sleep(wait)
            self._calls[key].append(self.clock())


def backoff_seconds(attempt: int, retry_after: str | None, cap: float = 60.0) -> float:
    """Honour retry-after when the server sends it; otherwise exponential. Always jittered."""
    base: float | None = None
    if retry_after:
        try:
            base = float(retry_after)
        except ValueError:
            base = None
    if base is None:
        base = 2.0**attempt
    return min(cap, base) + random.uniform(0, 0.5 + 0.25 * attempt)


def cache_key(model: str, messages: Any, tools: Any, json_mode: bool, temperature: float) -> str:
    blob = json.dumps(
        {"m": model, "msgs": messages, "tools": tools, "json": json_mode, "t": temperature},
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(blob.encode()).hexdigest()


class OpenAICompatLLM:
    """Works with any OpenAI-compatible endpoint (Groq, Ollama, OpenAI, vLLM...)."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client: Any = None,
        use_cache: bool = False,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.settings = s = settings or get_settings()
        self.provider: str = s.llm_provider
        # The SDK's own retries are off: we own retry policy so we can fail safe.
        self.client = client or openai.AsyncOpenAI(
            base_url=s.llm_base_url,
            api_key=s.llm_api_key,
            max_retries=0,
            timeout=s.llm_timeout_seconds,
        )
        self.limiter = RateLimiter(s.llm_max_rpm_per_model)
        self.use_cache = use_cache
        self.cache_dir = Path(s.llm_cache_dir)
        self.sleep = sleep

    def model_for(self, task: Task) -> str:
        s = self.settings
        return {
            "parser": s.llm_model_parser,
            "classifier": s.llm_model_classifier,
            "drafter": s.llm_model_drafter,
        }[task]

    def _est_cost(self, tokens_in: int, tokens_out: int) -> float:
        s = self.settings
        return round(
            tokens_in / 1e6 * s.llm_price_in_per_mtok + tokens_out / 1e6 * s.llm_price_out_per_mtok,
            8,
        )

    async def chat(
        self,
        *,
        task: Task,
        step: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        temperature: float = 0.0,
        sink: EventSink | None = None,
    ) -> LLMResult:
        model = self.model_for(task)
        key = cache_key(model, messages, tools, json_mode, temperature)
        if self.use_cache and (hit := self._cache_get(key)) is not None:
            await emit(sink, step, input={"messages": messages}, output=_out(hit), result=hit)
            return hit

        kwargs: dict[str, Any] = {"model": model, "messages": messages, "temperature": temperature}
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        result = await self._call_with_retries(kwargs, step, sink)
        if self.use_cache:
            self._cache_put(key, result)
        await emit(
            sink,
            step,
            input={"messages": messages},
            output=_out(result),
            result=result,
            est_cost_usd=self._est_cost(result.tokens_in, result.tokens_out),
        )
        return result

    async def _call_with_retries(
        self, kwargs: dict[str, Any], step: str, sink: EventSink | None
    ) -> LLMResult:
        model = kwargs["model"]
        attempts = self.settings.llm_max_retries
        last_error = ""
        for attempt in range(attempts):
            await self.limiter.acquire(model)
            t0 = time.perf_counter()
            try:
                resp = await self.client.chat.completions.create(**kwargs)
            except openai.RateLimitError as e:
                retry_after = e.response.headers.get("retry-after") if e.response else None
                last_error = f"429 (retry-after={retry_after})"
                delay = backoff_seconds(attempt, retry_after)
            except (openai.APIConnectionError, openai.APITimeoutError) as e:
                last_error = type(e).__name__
                delay = backoff_seconds(attempt, None)
            except openai.APIStatusError as e:
                if e.status_code < 500:
                    # 400/401/404: retrying won't help.
                    await emit(sink, f"{step}:error", output={"error": str(e)[:500]})
                    raise LLMUnavailable(f"{e.status_code}: {str(e)[:200]}") from e
                last_error = f"{e.status_code}"
                delay = backoff_seconds(attempt, None)
            else:
                latency = int((time.perf_counter() - t0) * 1000)
                return _to_result(resp, model, self.provider, latency)

            await emit(
                sink,
                f"{step}:retry",
                output={"attempt": attempt + 1, "error": last_error, "sleep_s": round(delay, 2)},
            )
            if attempt < attempts - 1:
                await self.sleep(delay)
        raise LLMUnavailable(f"{model}: gave up after {attempts} attempts ({last_error})")

    def _cache_get(self, key: str) -> LLMResult | None:
        path = self.cache_dir / f"{key}.json"
        if not path.exists():
            return None
        data = json.loads(path.read_text())
        data["tool_calls"] = [ToolCall(**tc) for tc in data.get("tool_calls", [])]
        data["cached"] = True
        return LLMResult(**data)

    def _cache_put(self, key: str, result: LLMResult) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        (self.cache_dir / f"{key}.json").write_text(json.dumps(asdict(result)))


def _out(r: LLMResult) -> dict[str, Any]:
    return {
        "content": r.content,
        "tool_calls": [{"name": t.name, "arguments": t.arguments} for t in r.tool_calls],
        "cached": r.cached,
    }


def _to_result(resp: Any, model: str, provider: str, latency_ms: int) -> LLMResult:
    msg = resp.choices[0].message
    calls = [
        ToolCall(id=tc.id or f"call_{i}", name=tc.function.name, arguments=tc.function.arguments)
        for i, tc in enumerate(msg.tool_calls or [])
    ]
    usage = getattr(resp, "usage", None)
    return LLMResult(
        content=msg.content,
        tool_calls=calls,
        model=getattr(resp, "model", None) or model,
        provider=provider,
        tokens_in=getattr(usage, "prompt_tokens", 0) or 0,
        tokens_out=getattr(usage, "completion_tokens", 0) or 0,
        latency_ms=latency_ms,
    )
