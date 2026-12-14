"""M5/M6: the whole flow, end to end, with FakeLLM + mock SMS + a recording queue."""

from __future__ import annotations

import json
import re
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.agent import orchestrator as wf
from app.agent.fake import FakeLLM, text, tool_call, unavailable
from app.agent.llm_client import LLMResult
from app.config import Settings
from app.models import (
    AgentEvent,
    Caregiver,
    Direction,
    Incident,
    IncidentStatus,
    IncidentType,
    Message,
    Offer,
    OfferStatus,
    Visit,
    VisitStatus,
)
from app.sms.mock import MockSms
from app.worker.queue import RecordingQueue
from tests.conftest import T0, at, make_caregiver, make_client, make_visit

IS, OS = IncidentStatus, OfferStatus


def smart_responder(confidence: float = 0.95, replies: dict[str, dict] | None = None):
    """A FakeLLM that behaves like a well-behaved model for the happy path."""
    replies = replies or {}

    def respond(task, messages, tools) -> LLMResult:
        if task == "parser":
            tool_msgs = [m for m in messages if m.get("role") == "tool"]
            if not tool_msgs:
                return tool_call("find_visits", {"client_name": "rao"})
            visits = json.loads(tool_msgs[-1]["content"]).get("visits", [])
            vid = visits[0]["visit_id"] if visits else None
            return tool_call(
                "submit_parse",
                {"visit_id": vid, "reason": "illness", "confidence": confidence, "ambiguities": []},
            )
        if task == "drafter":
            first = re.search(r"first name: (\w+)", messages[-1]["content"]).group(1)
            return text(f"Hi {first}, open shift in Astoria tomorrow 9-1. Reply YES or NO.")
        reply = messages[-1]["content"].split("Reply: ", 1)[1]
        return text(json.dumps(replies.get(reply, {"intent": "UNCLEAR", "summary": reply})))

    return respond


@pytest.fixture
def clock():
    now = [T0]
    return now


def make_deps(clock, llm=None, **settings) -> wf.Deps:
    s = Settings(
        agency_timezone="America/New_York", offer_batch_size=2, max_candidates=5, **settings
    )
    return wf.Deps(
        llm=llm or FakeLLM(responder=smart_responder()),
        sms=MockSms(),
        queue=RecordingQueue(),
        settings=s,
        clock=lambda: clock[0],
    )


async def world(session, n_backups=5):
    priya = await make_caregiver(session, name="Priya Sharma", skills=["hoyer_lift"])
    rao = await make_client(session, name="Asha Rao", required_skills=["hoyer_lift"])
    visit = await make_visit(session, rao, at(25), hours=4, caregiver=priya)  # tomorrow 9am
    backups = [
        await make_caregiver(
            session, name=f"Backup{i} Person", skills=["hoyer_lift"], lat=40.76 + i * 0.01
        )
        for i in range(n_backups)
    ]
    await make_caregiver(session, name="Noskill Nina", skills=[])  # never offered
    await session.commit()
    return priya, rao, visit, backups


async def run_jobs(session, deps):
    """Drain the recording queue like the worker would."""
    q: RecordingQueue = deps.queue  # type: ignore[assignment]
    for args in q.pop("send_offers"):
        await wf.send_offers(session, deps, *args)


async def offers_of(session, inc_id):
    q = select(Offer).where(Offer.incident_id == inc_id).order_by(Offer.rank)
    return (await session.scalars(q.execution_options(populate_existing=True))).all()


async def fresh(session, model, id_):
    """Reload one row from the DB (other sessions/commits may have changed it)."""
    return await session.get_one(model, id_, populate_existing=True)


async def test_happy_path_call_off_to_filled(session, clock):
    priya, _, visit, backups = await world(session)
    deps = make_deps(clock)

    inc = await wf.create_incident_from_text(session, deps, "cant make mrs rao 9am tmrw, fever")
    await session.refresh(inc)
    assert inc.status == IS.AWAITING_APPROVAL and inc.visit_id == visit.id
    assert inc.caregiver_id == priya.id
    await session.refresh(visit)
    assert visit.status == VisitStatus.OPEN and visit.caregiver_id is None

    offers = await offers_of(session, inc.id)
    assert [o.status for o in offers] == [OS.DRAFT, OS.DRAFT]  # batch of 2
    assert {o.caregiver_id for o in offers} <= {b.id for b in backups}
    assert deps.sms.sent == []  # nothing sent before approval

    await wf.approve_batch(session, deps, inc.id, edits={offers[0].id: "Edited. YES or NO?"})
    await run_jobs(session, deps)
    offers = await offers_of(session, inc.id)
    assert [o.status for o in offers] == [OS.SENT, OS.SENT]
    assert deps.sms.sent[0][1] == "Edited. YES or NO?"
    expiries = deps.queue.pop("expire_offer")
    assert len(expiries) == 2

    # Second caregiver says yes first.
    winner = await session.get_one(type(backups[0]), offers[1].caregiver_id)
    msg_id = await wf.record_inbound(session, winner.phone, "yes", "SM-1")
    res = await wf.process_inbound(session, deps, msg_id)
    assert res["accept"] == "ACCEPTED"

    inc = await fresh(session, Incident, inc.id)
    visit = await fresh(session, Visit, visit.id)
    assert inc.status == IS.FILLED and visit.caregiver_id == winner.id
    offers = await offers_of(session, inc.id)
    assert [o.status for o in offers] == [OS.SUPERSEDED, OS.ACCEPTED]
    texts = [b for _, b in deps.sms.sent]
    assert any("Confirmed" in b for b in texts)
    assert any("has been filled" in b for b in texts)  # the other caregiver is told

    # The late "yes" from the loser gets a polite no.
    loser = await session.get_one(type(backups[0]), offers[0].caregiver_id)
    msg2 = await wf.record_inbound(session, loser.phone, "yes!", "SM-2")
    assert (await wf.process_inbound(session, deps, msg2))["status"] == "late_reply"

    steps = (
        await session.scalars(select(AgentEvent.step).where(AgentEvent.incident_id == inc.id))
    ).all()
    for s in (
        "received",
        "parse",
        "parse:result",
        "visit:opened",
        "rank",
        "draft",
        "coordinator:approved",
        "sms:sent",
        "classify:shortcut",
        "accept",
    ):
        assert s in steps, s


async def test_low_confidence_waits_for_coordinator(session, clock):
    _, _, visit, _ = await world(session)
    deps = make_deps(clock, llm=FakeLLM(responder=smart_responder(confidence=0.5)))
    inc = await wf.create_incident_from_text(session, deps, "rao cant")
    await session.refresh(inc)
    assert inc.status == IS.NEEDS_CONFIRMATION
    await session.refresh(visit)
    assert visit.status == VisitStatus.SCHEDULED  # untouched until a human confirms
    assert inc.parsed_json["candidates"][0]["visit_id"] == visit.id

    await wf.confirm_incident(session, deps, inc.id, visit.id)
    assert (await fresh(session, Incident, inc.id)).status == IS.AWAITING_APPROVAL
    with pytest.raises(wf.WorkflowError):
        await wf.confirm_incident(session, deps, inc.id, visit.id)


async def test_llm_down_escalates(session, clock):
    await world(session)
    deps = make_deps(clock, llm=FakeLLM({"parser": [unavailable()]}))
    inc = await wf.create_incident_from_text(session, deps, "cant make it")
    await session.refresh(inc)
    assert (inc.status, inc.escalation_reason) == (IS.ESCALATED, "LLM_UNAVAILABLE")

    # The coordinator can still take over by picking the visit by hand.
    deps.llm = FakeLLM(responder=smart_responder())
    visit_id = (await session.scalars(select(Visit.id).order_by(Visit.id))).first()
    await wf.confirm_incident(session, deps, inc.id, visit_id)
    assert (await fresh(session, Incident, inc.id)).status == IS.AWAITING_APPROVAL


async def test_parser_garbage_goes_to_human(session, clock):
    await world(session)
    deps = make_deps(clock, llm=FakeLLM({"parser": [text("idk"), text("still idk")]}))
    inc = await wf.create_incident_from_text(session, deps, "cant make it")
    await session.refresh(inc)
    assert inc.status == IS.NEEDS_CONFIRMATION


async def test_no_candidates_escalates(session, clock):
    await world(session, n_backups=0)
    deps = make_deps(clock)
    inc = await wf.create_incident_from_text(session, deps, "cant make mrs rao")
    await session.refresh(inc)
    assert (inc.status, inc.escalation_reason) == (IS.ESCALATED, "NO_CANDIDATES")


async def _send_first_batch(session, deps):
    inc = await wf.create_incident_from_text(session, deps, "cant make mrs rao")
    await wf.approve_batch(session, deps, inc.id)
    await run_jobs(session, deps)
    deps.queue.pop("expire_offer")
    return inc


async def test_expiry_then_next_batch_then_exhausted(session, clock):
    await world(session, n_backups=3)  # 3 eligible, batch size 2 -> batches of 2, 1
    deps = make_deps(clock)
    inc = await _send_first_batch(session, deps)
    inc_id = inc.id
    offers = await offers_of(session, inc_id)
    ids = [o.id for o in offers]

    # Expiry job firing early does nothing (and reschedules).
    await wf.expire_offer(session, deps, ids[0])
    assert (await offers_of(session, inc_id))[0].status == OS.SENT
    assert deps.queue.pop("expire_offer")

    clock[0] = T0 + timedelta(minutes=11)
    await wf.expire_offer(session, deps, ids[0])
    await wf.expire_offer(session, deps, ids[0])  # running twice is harmless
    assert (await fresh(session, Incident, inc_id)).status == IS.OFFERING  # one still out

    await wf.expire_offer(session, deps, ids[1])
    inc_row = await fresh(session, Incident, inc_id)
    assert inc_row.status == IS.AWAITING_APPROVAL and inc_row.current_batch == 2
    offers = await offers_of(session, inc_id)
    assert [o.status for o in offers] == [OS.EXPIRED, OS.EXPIRED, OS.DRAFT]
    assert offers[2].batch == 2

    await wf.approve_batch(session, deps, inc_id)
    await run_jobs(session, deps)
    phone = (await session.get_one(Caregiver, offers[2].caregiver_id)).phone
    await wf.process_inbound(session, deps, await wf.record_inbound(session, phone, "no", "SM-9"))
    inc_row = await fresh(session, Incident, inc_id)
    assert (inc_row.status, inc_row.escalation_reason) == (IS.ESCALATED, "EXHAUSTED")


async def test_counter_goes_to_coordinator(session, clock):
    await world(session)
    replies = {
        "can do 10 instead?": {
            "intent": "COUNTER",
            "counter_time": "10:00",
            "summary": "can start at 10",
        }
    }
    deps = make_deps(clock, llm=FakeLLM(responder=smart_responder(replies=replies)))
    inc = await _send_first_batch(session, deps)
    inc_id = inc.id
    offers = await offers_of(session, inc_id)
    ids = [o.id for o in offers]
    cg_ids = [o.caregiver_id for o in offers]
    phone = (await session.get_one(Caregiver, cg_ids[0])).phone
    msg = await wf.record_inbound(session, phone, "can do 10 instead?", "SM-c")
    assert (await wf.process_inbound(session, deps, msg))["intent"] == "COUNTER"
    offers = await offers_of(session, inc_id)
    assert offers[0].status == OS.COUNTERED and offers[0].counter_time == "10:00"
    assert (await fresh(session, Incident, inc_id)).status == IS.OFFERING  # never auto-accepted

    visit = await fresh(session, Visit, (await fresh(session, Incident, inc_id)).visit_id)
    new = (visit.start_at + timedelta(hours=1), visit.end_at + timedelta(hours=1))
    res = await wf.resolve_counter(session, deps, ids[0], True, *new)
    assert res["outcome"] == "ACCEPTED"
    visit = await fresh(session, Visit, (await fresh(session, Incident, inc_id)).visit_id)
    assert visit.status == VisitStatus.FILLED and visit.start_at == new[0]


async def test_question_flags_for_review(session, clock):
    await world(session)
    replies = {"is there parking?": {"intent": "QUESTION", "summary": "asks about parking"}}
    deps = make_deps(clock, llm=FakeLLM(responder=smart_responder(replies=replies)))
    inc = await _send_first_batch(session, deps)
    inc_id = inc.id
    offers = await offers_of(session, inc_id)
    cg_ids = [o.caregiver_id for o in offers]
    phone = (await session.get_one(Caregiver, cg_ids[0])).phone
    await wf.process_inbound(
        session, deps, await wf.record_inbound(session, phone, "is there parking?", "SM-q")
    )
    offers = await offers_of(session, inc_id)
    assert offers[0].status == OS.SENT and offers[0].needs_review
    assert "parking" in offers[0].reply_summary


async def test_inbound_is_idempotent(session, clock):
    await world(session)
    deps = make_deps(clock)
    first = await wf.record_inbound(session, "+1999", "hi", "SM-dup")
    again = await wf.record_inbound(session, "+1999", "hi", "SM-dup")
    assert first is not None and again is None
    assert (await wf.process_inbound(session, deps, first))["status"] == "unknown_sender"
    assert (await wf.process_inbound(session, deps, first))["status"] == "already_processed"


async def test_sms_from_caregiver_without_offer_starts_incident(session, clock):
    priya, _, visit, _ = await world(session)
    deps = make_deps(clock)
    msg = await wf.record_inbound(session, priya.phone, "sorry cant come to rao tmrw", "SM-p")
    res = await wf.process_inbound(session, deps, msg)
    assert res["status"] == "new_incident"
    inc = await fresh(session, Incident, res["incident_id"])
    assert inc.source == "SMS" and inc.from_phone == priya.phone and inc.visit_id == visit.id


async def test_duplicate_call_off_escalates(session, clock):
    await world(session)
    deps = make_deps(clock)
    await wf.create_incident_from_text(session, deps, "cant make mrs rao")
    # The visit is OPEN now, so find_visits no longer returns it -> needs a human.
    second = await wf.create_incident_from_text(session, deps, "priya cant make rao")
    await session.refresh(second)
    assert second.status == IS.NEEDS_CONFIRMATION


async def test_send_offers_is_idempotent(session, clock):
    await world(session)
    deps = make_deps(clock)
    inc = await wf.create_incident_from_text(session, deps, "cant make mrs rao")
    await wf.approve_batch(session, deps, inc.id)
    (args,) = deps.queue.pop("send_offers")
    await wf.send_offers(session, deps, *args)
    await wf.send_offers(session, deps, *args)
    assert len(deps.sms.sent) == 2
    out = (await session.scalars(select(Message).where(Message.direction == Direction.OUT))).all()
    assert len(out) == 2


async def test_sms_failure_flags_offer(session, clock):
    await world(session)
    deps = make_deps(clock)

    class Broken(MockSms):
        async def send(self, to, body):
            raise RuntimeError("provider down")

    deps.sms = Broken()
    inc = await wf.create_incident_from_text(session, deps, "cant make mrs rao")
    await wf.approve_batch(session, deps, inc.id)
    await run_jobs(session, deps)
    offers = await offers_of(session, inc.id)
    assert all(o.needs_review and "SMS send failed" in o.reply_summary for o in offers)


async def test_no_show_monitor(session, clock):
    priya, rao, visit, _ = await world(session)
    other = await make_visit(session, rao, at(-3), hours=2, caregiver=priya)  # clocked in fine
    other.clock_in_at = at(-3)
    other.status = VisitStatus.IN_PROGRESS
    await session.commit()
    deps = make_deps(clock)

    clock[0] = visit.start_at + timedelta(minutes=10)
    assert await wf.clock_in_monitor(session, deps) == []  # still inside the grace period

    clock[0] = visit.start_at + timedelta(minutes=16)
    (inc_id,) = await wf.clock_in_monitor(session, deps)
    assert await wf.clock_in_monitor(session, deps) == []  # no duplicates on the next tick
    inc = await fresh(session, Incident, inc_id)
    await session.refresh(inc)
    assert inc.type == IncidentType.NO_SHOW and inc.source == "MONITOR"
    assert inc.status == IS.AWAITING_APPROVAL and inc.caregiver_id == priya.id
    await session.refresh(visit)
    assert visit.status == VisitStatus.OPEN
    # Note: the parser LLM was never called for a no-show.
    assert all(c["task"] != "parser" for c in deps.llm.calls)  # type: ignore[attr-defined]


async def test_llm_down_during_drafting_uses_template_once(session, clock):
    """Only the first draft waits on the dead model; the rest skip straight to template."""
    await world(session)
    good = FakeLLM(responder=smart_responder())

    class DraftsDown(FakeLLM):
        async def chat(self, **kw):
            if kw["task"] == "drafter":
                self.calls.append(kw)
                raise unavailable()
            return await good.chat(**kw)

    llm = DraftsDown()
    deps = make_deps(clock, llm=llm)
    inc = await wf.create_incident_from_text(session, deps, "cant make mrs rao")
    offers = await offers_of(session, inc.id)
    assert len(offers) == 2 and all("Reply YES" in o.draft_text for o in offers)
    assert len(llm.calls) == 1
