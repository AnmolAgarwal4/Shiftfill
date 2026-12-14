"""The workflow: incident -> parse -> rank -> draft -> approve -> send -> replies -> fill.

Not an autonomous agent loop: each step is an ordinary function that calls at most
one small LLM component, then plain code decides what happens next. Every state
change goes through app/domain/transitions.py. Every step writes an agent_event.

All functions commit their own work (the API and the worker call them the same way).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.classifier import Intent, classify_reply
from app.agent.drafter import DraftInput, draft_offer, safe_needs
from app.agent.events import db_sink
from app.agent.llm_client import LLM, LLMUnavailable, emit
from app.agent.parser import ParserFailed, parse_calloff
from app.agent.parser_tools import DbParserTools
from app.config import Settings
from app.domain import transitions as t
from app.domain.accept import AcceptOutcome, accept_offer
from app.domain.matching_repo import rank_for_visit
from app.models import (
    Caregiver,
    Client,
    Direction,
    Incident,
    IncidentSource,
    IncidentStatus,
    IncidentType,
    Message,
    Offer,
    OfferStatus,
    Visit,
    VisitStatus,
)
from app.sms.base import SmsSender
from app.worker.queue import JobQueue

IS, OS = IncidentStatus, OfferStatus
ACTIVE_INCIDENT = (
    IS.RECEIVED,
    IS.NEEDS_CONFIRMATION,
    IS.SEARCHING,
    IS.AWAITING_APPROVAL,
    IS.OFFERING,
    IS.EXHAUSTED,
)


@dataclass
class Deps:
    llm: LLM
    sms: SmsSender
    queue: JobQueue
    settings: Settings
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))

    def now(self) -> datetime:
        return self.clock()


class WorkflowError(Exception):
    """A request that doesn't fit the current state (shown to the coordinator as a 409)."""


# ------------------------------------------------------------------ incidents


async def create_incident_from_text(
    session: AsyncSession,
    deps: Deps,
    text: str,
    source: IncidentSource = IncidentSource.COORDINATOR,
    from_phone: str | None = None,
) -> Incident:
    inc = Incident(
        type=IncidentType.CALL_OFF,
        source=source,
        raw_message=text,
        from_phone=from_phone,
        status=IS.RECEIVED,
    )
    session.add(inc)
    await session.flush()
    await emit(
        db_sink(session, inc.id),
        "received",
        input={"text": text, "source": source, "from_phone": from_phone},
    )
    await session.commit()
    await run_parser(session, deps, inc)
    return inc


async def run_parser(session: AsyncSession, deps: Deps, inc: Incident) -> None:
    s = deps.settings
    sink = db_sink(session, inc.id)
    tools = DbParserTools(session, deps.now(), s.agency_timezone)
    try:
        out = await parse_calloff(
            deps.llm,
            tools,
            inc.raw_message,
            deps.now(),
            s.agency_timezone,
            from_phone=inc.from_phone,
            threshold=s.parser_confidence_threshold,
            sink=sink,
        )
    except LLMUnavailable as e:
        t.incident_escalate(inc, "LLM_UNAVAILABLE")
        await emit(sink, "escalated", output={"reason": "LLM_UNAVAILABLE", "error": str(e)})
        await session.commit()
        return
    except ParserFailed as e:
        # The model misbehaved; a human picks the visit. Not a dead end.
        t.incident_needs_confirmation(inc)
        inc.parsed_json = {"error": e.reason, "review_reasons": [e.reason], "candidates": []}
        await session.commit()
        return

    inc.parsed_json = {
        **out.result.model_dump(),
        "review_reasons": out.review_reasons,
        "candidates": out.candidate_visits,
    }
    inc.confidence = out.result.confidence
    inc.caregiver_id = out.result.caregiver_id
    if out.needs_confirmation or out.result.visit_id is None:
        t.incident_needs_confirmation(inc)
        await session.commit()
        return
    await _open_visit_and_search(session, deps, inc, out.result.visit_id)


async def confirm_incident(
    session: AsyncSession, deps: Deps, incident_id: int, visit_id: int
) -> Incident:
    inc = await _lock_incident(session, incident_id)
    manual_takeover = inc.status == IS.ESCALATED and inc.visit_id is None
    if inc.status != IS.NEEDS_CONFIRMATION and not manual_takeover:
        raise WorkflowError(f"incident is {inc.status}; nothing to confirm")
    visit = await session.get(Visit, visit_id)
    if visit is None:
        raise WorkflowError("visit not found")
    inc.caregiver_id = visit.caregiver_id
    await emit(db_sink(session, inc.id), "coordinator:confirmed", input={"visit_id": visit_id})
    await _open_visit_and_search(session, deps, inc, visit_id)
    return inc


async def _open_visit_and_search(
    session: AsyncSession, deps: Deps, inc: Incident, visit_id: int
) -> None:
    sink = db_sink(session, inc.id)
    visit = (
        await session.scalars(
            select(Visit)
            .where(Visit.id == visit_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one()
    dup = await session.scalar(
        select(Incident.id).where(
            Incident.visit_id == visit_id,
            Incident.id != inc.id,
            Incident.status.in_(ACTIVE_INCIDENT + (IS.ESCALATED,)),
        )
    )
    if dup is not None:
        inc.visit_id = visit_id
        t.incident_escalate(inc, f"DUPLICATE_OF_{dup}")
        await emit(sink, "escalated", output={"reason": "duplicate", "incident_id": dup})
        await session.commit()
        return
    if visit.status in (VisitStatus.SCHEDULED, VisitStatus.FILLED):
        t.visit_open(visit)
    elif visit.status != VisitStatus.OPEN:
        inc.visit_id = visit_id
        t.incident_escalate(inc, f"VISIT_{visit.status}")
        await session.commit()
        return
    t.incident_start_search(inc, visit_id)
    await emit(sink, "visit:opened", output={"visit_id": visit_id})
    await session.commit()
    await search_and_draft(session, deps, inc.id)


async def search_and_draft(session: AsyncSession, deps: Deps, incident_id: int) -> None:
    """Rank (plain code), draft offers for the next batch (LLM), wait for approval."""
    s = deps.settings
    inc = await _lock_incident(session, incident_id)
    if inc.status != IS.SEARCHING or inc.visit_id is None:
        return
    sink = db_sink(session, inc.id)
    offered = list(
        (await session.scalars(select(Offer.caregiver_id).where(Offer.incident_id == inc.id))).all()
    )
    remaining = s.max_candidates - len(offered)
    # Never offer the shift back to the caregiver who called off / didn't show.
    exclude = offered + ([inc.caregiver_id] if inc.caregiver_id else [])
    ranked = await rank_for_visit(session, inc.visit_id, exclude_ids=exclude, settings=s)
    batch_candidates = ranked.candidates[: max(0, min(s.offer_batch_size, remaining))]
    await emit(
        sink,
        "rank",
        output={
            "candidates": [c.__dict__ for c in ranked.candidates],
            "excluded_counts": _count_reasons(ranked.excluded),
            "batch": [c.caregiver_id for c in batch_candidates],
        },
    )
    if not batch_candidates:
        if inc.current_batch == 0:
            t.incident_escalate(inc, "NO_CANDIDATES")
        else:
            t.incident_exhausted(inc)
            t.incident_escalate(inc, "EXHAUSTED")
        await emit(sink, "escalated", output={"reason": inc.escalation_reason})
        await session.commit()
        return

    visit = await session.get_one(Visit, inc.visit_id)
    client = await session.get_one(Client, visit.client_id)
    batch_no = inc.current_batch + 1
    llm_down = False
    for i, cand in enumerate(batch_candidates):
        cg = await session.get_one(Caregiver, cand.caregiver_id)
        draft = await draft_offer(
            deps.llm, draft_input(visit, client, cg, s), sink, skip_llm=llm_down
        )
        # Circuit breaker: if the model is down, don't make every draft wait out retries.
        llm_down = llm_down or any(p.startswith("llm_unavailable") for p in draft.problems)
        session.add(
            Offer(
                incident_id=inc.id,
                visit_id=visit.id,
                caregiver_id=cg.id,
                rank=len(offered) + i + 1,
                batch=batch_no,
                score=cand.score,
                score_breakdown_json={
                    **cand.breakdown,
                    "distance_km": cand.distance_km,
                    "hours_this_week": cand.hours_this_week,
                },
                draft_text=draft.text,
                status=OS.DRAFT,
            )
        )
    t.incident_await_approval(inc)
    await session.commit()


def draft_input(visit: Visit, client: Client, cg: Caregiver, s: Settings) -> DraftInput:
    tz = ZoneInfo(s.agency_timezone)
    start, end = visit.start_at.astimezone(tz), visit.end_at.astimezone(tz)
    client_parts = client.name.split()
    cg_parts = cg.name.split()
    short = client_parts[0] + (f" {client_parts[-1][0]}." if len(client_parts) > 1 else "")
    return DraftInput(
        caregiver_first_name=cg_parts[0],
        client_short_name=short,
        date_str=start.strftime("%a %b %-d"),
        time_str=f"{start.strftime('%-I:%M %p')}-{end.strftime('%-I:%M %p')}",
        area=client.area or "the client's area",
        needs=safe_needs(client.required_skills or []),
        forbidden_names=[p for p in client_parts[1:] + cg_parts[1:] if len(p) > 1],
        forbidden_phrases=[client.address] + ([client.notes] if client.notes else []),
    )


async def approve_batch(
    session: AsyncSession,
    deps: Deps,
    incident_id: int,
    edits: dict[int, str] | None = None,
    offer_ids: list[int] | None = None,
) -> list[int]:
    """The coordinator approves drafted offers (optionally editing text). Nothing is sent before."""
    inc = await _lock_incident(session, incident_id)
    if inc.status != IS.AWAITING_APPROVAL:
        raise WorkflowError(f"incident is {inc.status}, not AWAITING_APPROVAL")
    drafts = (
        await session.scalars(
            select(Offer)
            .where(Offer.incident_id == inc.id, Offer.status == OS.DRAFT)
            .order_by(Offer.rank)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).all()
    chosen = [o for o in drafts if offer_ids is None or o.id in offer_ids]
    if not chosen:
        raise WorkflowError("no draft offers to approve")
    edits = edits or {}
    for o in chosen:
        t.offer_approve(o, edits.get(o.id))
    for o in drafts:
        if o not in chosen:
            t.offer_supersede(o)  # coordinator left this one out
    t.incident_start_offering(inc)
    ids = [o.id for o in chosen]
    await emit(
        db_sink(session, inc.id),
        "coordinator:approved",
        input={"offer_ids": ids, "edited": sorted(edits)},
    )
    await session.commit()
    await deps.queue.enqueue(
        "send_offers", inc.id, ids, job_id=f"send:{inc.id}:{inc.current_batch}"
    )
    return ids


# ------------------------------------------------------------------ jobs


async def send_offers(
    session: AsyncSession, deps: Deps, incident_id: int, offer_ids: list[int]
) -> None:
    """Job. Idempotent: only APPROVED offers are sent; re-running skips the rest."""
    timeout = timedelta(minutes=deps.settings.offer_timeout_minutes)
    sink = db_sink(session, incident_id)
    for oid in offer_ids:
        offer = (
            await session.scalars(
                select(Offer)
                .where(Offer.id == oid)
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        if offer is None or offer.status != OS.APPROVED:
            await session.rollback()
            continue
        cg = await session.get_one(Caregiver, offer.caregiver_id)
        now = deps.now()
        # Mark SENT and commit *before* calling the provider: a crash can lose a text
        # (coordinator sees it expire) but can never send the same offer twice.
        t.offer_sent(offer, now, now + timeout)
        await session.commit()
        try:
            provider_id = await deps.sms.send(cg.phone, offer.draft_text)
        except Exception as e:  # noqa: BLE001 - any provider failure goes to a human
            t.offer_flag_for_review(offer, f"SMS send failed: {e}"[:200])
            await emit(sink, "sms:send_failed", input={"offer_id": oid}, output=str(e)[:300])
            await session.commit()
            continue
        session.add(
            Message(
                direction=Direction.OUT,
                phone=cg.phone,
                body=offer.draft_text,
                provider_message_id=provider_id,
                offer_id=offer.id,
            )
        )
        await emit(sink, "sms:sent", input={"offer_id": oid, "to": cg.name})
        await session.commit()
        await deps.queue.enqueue("expire_offer", oid, defer_by=timeout, job_id=f"expire:{oid}")


async def expire_offer(session: AsyncSession, deps: Deps, offer_id: int) -> None:
    """Job. Re-checks state: a reply may have arrived, or the job may run twice."""
    offer = (
        await session.scalars(
            select(Offer)
            .where(Offer.id == offer_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if offer is None or offer.status != OS.SENT or offer.expires_at is None:
        await session.rollback()
        return
    now = deps.now()
    expires_at = offer.expires_at
    if now < expires_at - timedelta(seconds=2):
        # Ran early (clock skew / manual run): try again later.
        await session.rollback()
        await deps.queue.enqueue(
            "expire_offer",
            offer_id,
            defer_by=expires_at - now,
            job_id=f"expire:{offer_id}:retry",
        )
        return
    t.offer_expire(offer)
    await emit(db_sink(session, offer.incident_id), "offer:expired", input={"offer_id": offer_id})
    incident_id = offer.incident_id
    await session.commit()
    await maybe_advance_batch(session, deps, incident_id)


async def maybe_advance_batch(session: AsyncSession, deps: Deps, incident_id: int) -> None:
    """If every offer in the current batch is answered or expired, draft the next batch."""
    inc = await _lock_incident(session, incident_id)
    if inc.status != IS.OFFERING:
        await session.rollback()
        return
    pending = await session.scalar(
        select(func.count())
        .select_from(Offer)
        .where(
            Offer.incident_id == inc.id,
            Offer.batch == inc.current_batch,
            Offer.status.in_((OS.APPROVED, OS.SENT)),
        )
    )
    if pending:
        await session.rollback()
        return
    t.incident_start_search(inc)
    await emit(db_sink(session, inc.id), "batch:done", output={"batch": inc.current_batch})
    await session.commit()
    await search_and_draft(session, deps, inc.id)


async def clock_in_monitor(session: AsyncSession, deps: Deps) -> list[int]:
    """Cron. Visits with no clock-in `grace` minutes after start become NO_SHOW incidents."""
    # Only one monitor at a time, even if two workers run the cron.
    got = await session.scalar(select(func.pg_try_advisory_xact_lock(7_420_001)))
    if not got:
        await session.rollback()
        return []
    now = deps.now()
    grace = timedelta(minutes=deps.settings.no_show_grace_minutes)
    has_incident = select(Incident.id).where(Incident.visit_id == Visit.id).exists()
    visits = (
        await session.scalars(
            select(Visit)
            .where(
                Visit.status.in_((VisitStatus.SCHEDULED, VisitStatus.FILLED)),
                Visit.clock_in_at.is_(None),
                Visit.caregiver_id.is_not(None),
                Visit.start_at + grace < now,
                Visit.start_at > now - timedelta(hours=12),  # don't resurrect old history
                ~has_incident,
            )
            .order_by(Visit.start_at)
        )
    ).all()
    created: list[tuple[int, int]] = []
    for v in visits:
        inc = Incident(
            type=IncidentType.NO_SHOW,
            source=IncidentSource.MONITOR,
            raw_message=f"No clock-in {deps.settings.no_show_grace_minutes} min after "
            f"start (visit {v.id})",
            visit_id=v.id,
            caregiver_id=v.caregiver_id,
            confidence=1.0,
            parsed_json={"visit_id": v.id, "reason": "no_show"},
            status=IS.RECEIVED,
        )
        session.add(inc)
        await session.flush()
        await emit(db_sink(session, inc.id), "monitor:no_show", output={"visit_id": v.id})
        created.append((inc.id, v.id))
    await session.commit()
    for inc_id, visit_id in created:
        inc = await session.get_one(Incident, inc_id)
        await _open_visit_and_search(session, deps, inc, visit_id)
    return [i for i, _ in created]


# ------------------------------------------------------------------ inbound SMS


async def record_inbound(
    session: AsyncSession, phone: str, body: str, provider_message_id: str
) -> int | None:
    """Store an inbound SMS. Returns None if this provider id was already seen (a retry)."""
    stmt = (
        insert(Message)
        .values(
            direction=Direction.IN, phone=phone, body=body, provider_message_id=provider_message_id
        )
        .on_conflict_do_nothing(index_elements=["provider_message_id"])
        .returning(Message.id)
    )
    msg_id = await session.scalar(stmt)
    await session.commit()
    return msg_id


async def process_inbound(session: AsyncSession, deps: Deps, message_id: int) -> dict[str, Any]:
    """Classify a caregiver's reply and act on it. Safe to run twice (processed_at)."""
    msg = (
        await session.scalars(
            select(Message)
            .where(Message.id == message_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one()
    if msg.processed_at is not None:
        await session.rollback()
        return {"status": "already_processed"}
    msg.processed_at = deps.now()
    phone, body = msg.phone, msg.body

    cg = await session.scalar(select(Caregiver).where(Caregiver.phone == phone))
    if cg is None:
        await session.commit()
        return {"status": "unknown_sender"}

    offer = await session.scalar(
        select(Offer)
        .where(Offer.caregiver_id == cg.id, Offer.status.in_((OS.SENT, OS.COUNTERED)))
        .order_by(Offer.sent_at.desc().nulls_last(), Offer.id.desc())
        .limit(1)
    )
    if offer is None:
        recent = await session.scalar(
            select(Offer)
            .where(
                Offer.caregiver_id == cg.id,
                Offer.status.in_((OS.SUPERSEDED, OS.EXPIRED)),
                Offer.sent_at > deps.now() - timedelta(hours=12),
            )
            .order_by(Offer.sent_at.desc())
            .limit(1)
        )
        if recent is not None:
            # A late reply to a closed offer: tell them, don't start a new incident.
            msg.offer_id = recent.id
            await session.commit()
            await _reply(
                session,
                deps,
                cg.phone,
                recent.id,
                f"Thanks {cg.name.split()[0]}! That shift is no longer available.",
            )
            return {"status": "late_reply", "offer_id": recent.id}
        # Not about an offer: treat it as a possible call-off from this caregiver.
        await session.commit()
        inc = await create_incident_from_text(session, deps, body, IncidentSource.SMS, phone)
        return {"status": "new_incident", "incident_id": inc.id}

    msg.offer_id = offer.id
    offer_id, incident_id = offer.id, offer.incident_id
    sink = db_sink(session, incident_id)
    c = await classify_reply(deps.llm, _offer_summary(offer), body, sink)
    now = deps.now()

    if c.intent == Intent.ACCEPT and offer.status == OS.SENT:
        await session.commit()
        res = await accept_offer(session, offer_id, now)
        await emit(
            sink,
            "accept",
            input={"offer_id": offer_id},
            output={"outcome": res.outcome, "detail": res.detail},
        )
        await session.commit()
        first = cg.name.split()[0]
        if res.outcome == AcceptOutcome.ACCEPTED:
            await _reply(
                session,
                deps,
                cg.phone,
                offer_id,
                f"Confirmed, {first}! The shift is yours. Details to follow.",
            )
            await _notify_superseded(session, deps, incident_id)
        elif res.outcome == AcceptOutcome.ALREADY_FILLED:
            await _reply(
                session,
                deps,
                cg.phone,
                offer_id,
                f"Thanks {first}! This shift was just filled by someone else.",
            )
        else:
            offer = await session.get_one(Offer, offer_id)
            if offer.status in (OS.SENT, OS.COUNTERED):
                t.offer_flag_for_review(offer, f"accepted but {res.outcome}: {res.detail}")
            await session.commit()
            await _reply(
                session,
                deps,
                cg.phone,
                offer_id,
                f"Thanks {first}! A coordinator will confirm with you shortly.",
            )
        return {"status": "classified", "intent": c.intent, "accept": res.outcome}

    if c.intent == Intent.DECLINE and offer.status == OS.SENT:
        t.offer_decline(offer, now, c.summary)
        await session.commit()
        await maybe_advance_batch(session, deps, incident_id)
    elif c.intent == Intent.COUNTER and offer.status == OS.SENT:
        t.offer_counter(offer, now, c.counter_time, c.summary)
        await session.commit()
        await maybe_advance_batch(session, deps, incident_id)
    else:
        # QUESTION, UNCLEAR, or anything on an already-countered offer -> a human reads it.
        t.offer_flag_for_review(offer, f"{c.intent}: {c.summary}"[:500])
        await session.commit()
    return {"status": "classified", "intent": c.intent}


async def resolve_counter(
    session: AsyncSession,
    deps: Deps,
    offer_id: int,
    accept: bool,
    new_start: datetime | None = None,
    new_end: datetime | None = None,
) -> dict[str, Any]:
    offer = await session.get(Offer, offer_id)
    if offer is None:
        raise WorkflowError("offer not found")
    if offer.status not in (OS.COUNTERED, OS.SENT) or not offer.needs_review:
        raise WorkflowError(f"offer is {offer.status} and not waiting on the coordinator")
    incident_id, cg_id = offer.incident_id, offer.caregiver_id
    sink = db_sink(session, incident_id)
    cg = await session.get_one(Caregiver, cg_id)
    first = cg.name.split()[0]
    if not accept:
        if offer.status == OS.COUNTERED:
            t.offer_decline(offer, deps.now(), "counter rejected by coordinator")
        else:
            offer.needs_review = False
        await emit(sink, "coordinator:counter_rejected", input={"offer_id": offer_id})
        await session.commit()
        await _reply(
            session, deps, cg.phone, offer_id, f"Thanks {first}, we can't make that work this time."
        )
        await maybe_advance_batch(session, deps, incident_id)
        return {"outcome": "REJECTED"}
    times = (new_start, new_end) if new_start and new_end else None
    await session.commit()
    res = await accept_offer(session, offer_id, deps.now(), allow_countered=True, new_times=times)
    await emit(
        sink,
        "coordinator:counter_accepted",
        input={"offer_id": offer_id},
        output={"outcome": res.outcome, "detail": res.detail},
    )
    await session.commit()
    if res.won:
        await _reply(session, deps, cg.phone, offer_id, f"Confirmed, {first}! The shift is yours.")
        await _notify_superseded(session, deps, incident_id)
    return {"outcome": res.outcome, "detail": res.detail}


# ------------------------------------------------------------------ helpers


async def _reply(
    session: AsyncSession, deps: Deps, phone: str, offer_id: int | None, body: str
) -> None:
    try:
        pid = await deps.sms.send(phone, body)
    except Exception:  # noqa: BLE001 - a failed courtesy text must not undo a fill
        return
    session.add(
        Message(
            direction=Direction.OUT,
            phone=phone,
            body=body,
            provider_message_id=pid,
            offer_id=offer_id,
        )
    )
    await session.commit()


async def _notify_superseded(session: AsyncSession, deps: Deps, incident_id: int) -> None:
    """Tell caregivers who were texted (and hadn't declined) that the shift is gone."""
    rows = (
        await session.execute(
            select(Offer.id, Caregiver.phone, Caregiver.name)
            .join(Caregiver, Caregiver.id == Offer.caregiver_id)
            .where(
                Offer.incident_id == incident_id,
                Offer.status == OS.SUPERSEDED,
                Offer.sent_at.is_not(None),
            )
        )
    ).all()
    for oid, phone, name in rows:
        await _reply(
            session,
            deps,
            phone,
            oid,
            f"Thanks {name.split()[0]}, this shift has been filled. No action needed.",
        )


async def _lock_incident(session: AsyncSession, incident_id: int) -> Incident:
    inc = (
        await session.scalars(
            select(Incident)
            .where(Incident.id == incident_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if inc is None:
        raise WorkflowError("incident not found")
    return inc


def _offer_summary(offer: Offer) -> str:
    return offer.draft_text


def _count_reasons(excluded: dict[int, list[Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for reasons in excluded.values():
        for r in reasons:
            out[str(r)] = out.get(str(r), 0) + 1
    return out
