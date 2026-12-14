"""M4: call-off parser with FakeLLM and fake tools."""

import pytest

from app.agent.events import MemorySink
from app.agent.fake import FakeLLM, text, tool_call, unavailable
from app.agent.llm_client import LLMUnavailable
from app.agent.parser import FindVisitsArgs, ParserFailed, parse_calloff
from tests.conftest import T0

VISITS = [
    {
        "visit_id": 11,
        "client_name": "Asha Rao",
        "caregiver_id": 5,
        "caregiver_name": "Priya S",
        "start": "Mon 2026-01-05 09:00",
        "end": "13:00",
        "status": "SCHEDULED",
    },
    {
        "visit_id": 12,
        "client_name": "Asha Rao",
        "caregiver_id": 6,
        "caregiver_name": "Maria L",
        "start": "Mon 2026-01-05 15:00",
        "end": "17:00",
        "status": "SCHEDULED",
    },
]


class Tools:
    def __init__(self, rows=VISITS, phones=None):
        self.rows = rows
        self.phones = phones or {}
        self.queries: list[FindVisitsArgs] = []

    async def find_visits(self, args):
        self.queries.append(args)
        return self.rows

    async def get_caregiver_by_phone(self, phone):
        return self.phones.get(phone)


def submit(**kw):
    base = {
        "visit_id": 11,
        "caregiver_id": 5,
        "reason": "illness",
        "confidence": 0.95,
        "ambiguities": [],
    }
    base.update(kw)
    return tool_call("submit_parse", base)


async def run(script, tools=None, **kw):
    llm = FakeLLM({"parser": script})
    sink = MemorySink()
    out = await parse_calloff(
        llm,
        tools or Tools(),
        "cant make mrs rao 9am, fever",
        T0,
        "America/New_York",
        sink=sink,
        **kw,
    )
    return out, llm, sink


async def test_confident_parse():
    out, llm, sink = await run(
        [tool_call("find_visits", {"client_name": "rao", "time_hint": "9am"}), submit()]
    )
    assert not out.needs_confirmation
    assert out.result.visit_id == 11 and out.result.caregiver_id == 5
    assert out.llm_calls == 2
    steps = [e["step"] for e in sink.events]
    assert "tool:find_visits" in steps and steps[-1] == "parse:result"
    # Current time and timezone are given to the model.
    assert "Monday 2026-01-05 08:00" in llm.calls[0]["messages"][1]["content"]


async def test_low_confidence_needs_confirmation():
    out, _, _ = await run([tool_call("find_visits", {}), submit(confidence=0.6)])
    assert out.needs_confirmation
    assert any("confidence" in r for r in out.review_reasons)


async def test_ambiguity_needs_confirmation_even_if_confident():
    out, _, _ = await run(
        [
            tool_call("find_visits", {}),
            submit(confidence=0.9, ambiguities=["two visits for Mrs Rao"]),
        ]
    )
    assert out.needs_confirmation
    assert len(out.candidate_visits) == 2


async def test_invented_visit_id_is_rejected():
    out, _, _ = await run([tool_call("find_visits", {}), submit(visit_id=999)])
    assert out.needs_confirmation and out.result.visit_id is None
    assert any("not returned by find_visits" in r for r in out.review_reasons)


async def test_submit_without_searching_is_rejected():
    out, _, _ = await run([submit()])
    assert out.needs_confirmation


async def test_caregiver_mismatch():
    out, _, _ = await run([tool_call("find_visits", {}), submit(caregiver_id=6)])
    assert out.needs_confirmation


async def test_sms_sender_must_be_the_visits_caregiver():
    tools = Tools(phones={"+15550001": {"id": 6, "name": "Maria L"}})
    out, _, _ = await run(
        [
            tool_call("get_caregiver_by_phone", {"phone": "+15550001"}),
            tool_call("find_visits", {}),
            submit(),
        ],
        tools=tools,
        from_phone="+15550001",
    )
    assert any("sender" in r for r in out.review_reasons)


async def test_not_a_call_off():
    out, _, _ = await run(
        [tool_call("find_visits", {}), submit(is_call_off=False, visit_id=None, confidence=0.9)]
    )
    assert out.needs_confirmation and "not a call-off" in out.review_reasons


async def test_one_corrective_retry_on_bad_args_then_success():
    out, llm, sink = await run(
        [
            tool_call("find_visits", {"date": "tomorrow"}),  # invalid: not YYYY-MM-DD
            tool_call("find_visits", {"date": "2026-01-05"}),
            submit(),
        ]
    )
    assert not out.needs_confirmation and out.corrections == 1
    err_msg = llm.calls[1]["messages"][-1]
    assert err_msg["role"] == "tool" and "Invalid arguments" in err_msg["content"]
    assert any(e["step"] == "parse:invalid_args" for e in sink.events)


async def test_second_invalid_output_fails():
    with pytest.raises(ParserFailed, match="INVALID_MODEL_OUTPUT"):
        await run([tool_call("find_visits", "{not json"), text("I think it's visit 11")])


async def test_text_instead_of_tool_gets_a_nudge():
    out, llm, _ = await run([text("Visit 11."), tool_call("find_visits", {}), submit()])
    assert not out.needs_confirmation
    assert "must use the tools" in llm.calls[1]["messages"][-1]["content"]


async def test_never_submits():
    with pytest.raises(ParserFailed, match="NO_SUBMIT"):
        await run([tool_call("find_visits", {})] * 6)


async def test_llm_down_propagates():
    with pytest.raises(LLMUnavailable):
        await run([unavailable()])
