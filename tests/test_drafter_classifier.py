"""M4: drafter (with privacy checks) and reply classifier."""

import json

import pytest

from app.agent.classifier import Intent, classify_reply, shortcut
from app.agent.draft_rules import check_draft
from app.agent.drafter import DraftInput, draft_offer, safe_needs, template
from app.agent.events import MemorySink
from app.agent.fake import FakeLLM, text, unavailable

INP = DraftInput(
    caregiver_first_name="Priya",
    client_short_name="Asha R.",
    date_str="Mon Jan 5",
    time_str="9:00 AM-1:00 PM",
    area="Astoria",
    needs=["Hoyer lift transfers"],
    forbidden_names=["Rao", "Sharma"],
    forbidden_phrases=["12 Elm St"],
)
GOOD = (
    "Hi Priya, can you cover a shift with Asha R. in Astoria, Mon Jan 5, 9:00 AM-1:00 PM? "
    "Needs Hoyer lift transfers. Reply YES to take it or NO to pass."
)


@pytest.mark.parametrize(
    ("draft", "problem"),
    [
        ("x" * 330 + " yes no", "too_long"),
        ("Hi Priya, shift Mon 9am in Astoria", "missing_yes_no"),
        ("Hi Priya, Asha has dementia. Reply YES or NO", "diagnosis_word:dementia"),
        ("Hi Priya, shift for Asha Rao. Reply YES or NO", "last_name:Rao"),
        ("Hi Priya, at 12 Elm St. Reply YES or NO", "street_address"),
        ("Hi Priya, she needs insulin. Reply YES or NO", "diagnosis_word:insulin"),
    ],
)
def test_check_draft_catches(draft, problem):
    probs = check_draft(draft, ["Rao"], ["12 Elm St"])
    assert any(p.startswith(problem) for p in probs), probs


def test_good_draft_and_template_pass():
    assert check_draft(GOOD, INP.forbidden_names, INP.forbidden_phrases) == []
    assert check_draft(template(INP), INP.forbidden_names, INP.forbidden_phrases) == []


def test_safe_needs_never_leaks_diagnosis():
    needs = safe_needs(["dementia", "hoyer_lift", "unknown_skill"])
    assert needs == ["memory support experience", "Hoyer lift transfers"]
    assert all(check_draft(f"{n}. YES or NO") == [] for n in needs)


async def test_draft_good_first_try():
    out = await draft_offer(FakeLLM({"drafter": [text(GOOD)]}), INP)
    assert out.text == GOOD and not out.used_fallback


async def test_draft_bad_then_fixed():
    sink = MemorySink()
    llm = FakeLLM({"drafter": [text("Hi Priya, Asha Rao needs you. YES/NO"), text(GOOD)]})
    out = await draft_offer(llm, INP, sink)
    assert out.text == GOOD and out.attempts == 2
    assert "last_name" in llm.calls[1]["messages"][-1]["content"]
    assert any(e["step"] == "draft:rejected" for e in sink.events)


async def test_draft_falls_back_to_template():
    llm = FakeLLM({"drafter": [text("bad"), text("still bad")]})
    out = await draft_offer(llm, INP)
    assert out.used_fallback and out.text == template(INP)


async def test_draft_llm_down_uses_template():
    out = await draft_offer(FakeLLM({"drafter": [unavailable()]}), INP)
    assert out.used_fallback


# ------------------------------------------------------------ classifier


def j(**kw):
    return text(json.dumps(kw))


@pytest.mark.parametrize(
    ("reply", "intent"),
    [
        ("yes", Intent.ACCEPT),
        ("YES!", Intent.ACCEPT),
        ("Ok.", Intent.ACCEPT),
        ("👍", Intent.ACCEPT),
        ("no", Intent.DECLINE),
        ("nahi", Intent.DECLINE),
        ("yes but 10am", None),
        ("ok?", None),
    ],
)
def test_shortcuts_are_exact_only(reply, intent):
    assert shortcut(reply) == intent


async def test_shortcut_skips_llm():
    llm = FakeLLM({})
    c = await classify_reply(llm, "offer", "yes")
    assert c.intent == Intent.ACCEPT and c.source == "shortcut" and llm.calls == []


async def test_counter():
    llm = FakeLLM({"classifier": [j(intent="counter", counter_time="10:00", summary="can do 10")]})
    c = await classify_reply(llm, "offer", "can do 10 instead?")
    assert c.intent == Intent.COUNTER and c.counter_time == "10:00"


async def test_counter_time_dropped_for_other_intents():
    llm = FakeLLM({"classifier": [j(intent="ACCEPT", counter_time="10", summary="y")]})
    c = await classify_reply(llm, "offer", "sure np")
    assert c.counter_time is None


async def test_invalid_json_then_valid():
    llm = FakeLLM(
        {"classifier": [text("I think ACCEPT"), text('```json\n{"intent":"DECLINE"}\n```')]}
    )
    c = await classify_reply(llm, "offer", "cant sorry")
    assert c.intent == Intent.DECLINE


async def test_unreadable_twice_is_unclear_never_accept():
    llm = FakeLLM({"classifier": [text("ACCEPT!!"), j(intent="MAYBE")]})
    c = await classify_reply(llm, "offer", "hmm")
    assert c.intent == Intent.UNCLEAR and c.source == "fallback"


async def test_llm_down_is_unclear():
    c = await classify_reply(FakeLLM({"classifier": [unavailable()]}), "offer", "sounds good")
    assert c.intent == Intent.UNCLEAR


async def test_skip_llm_goes_straight_to_template():
    llm = FakeLLM({})
    out = await draft_offer(llm, INP, skip_llm=True)
    assert out.used_fallback and llm.calls == []
