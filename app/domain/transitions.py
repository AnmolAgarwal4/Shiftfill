"""Every state change goes through this module. See docs/SPEC.md section 5.

Each transition is a small function. An illegal transition raises
IllegalTransition, so a bug shows up as a loud error, not corrupted state.
These functions only mutate ORM objects; the caller owns the transaction.
"""

from __future__ import annotations

from datetime import datetime

from app.models import (
    Incident,
    IncidentStatus,
    Offer,
    OfferStatus,
    Visit,
    VisitStatus,
)

IS = IncidentStatus
OS = OfferStatus
VS = VisitStatus


class IllegalTransition(Exception):
    def __init__(self, kind: str, obj_id: int | None, frm: str, to: str) -> None:
        super().__init__(f"{kind} {obj_id}: illegal transition {frm} -> {to}")
        self.kind, self.obj_id, self.frm, self.to = kind, obj_id, frm, to


INCIDENT_TRANSITIONS: dict[IncidentStatus, frozenset[IncidentStatus]] = {
    IS.RECEIVED: frozenset({IS.NEEDS_CONFIRMATION, IS.SEARCHING, IS.ESCALATED}),
    IS.NEEDS_CONFIRMATION: frozenset({IS.SEARCHING, IS.ESCALATED}),
    IS.SEARCHING: frozenset({IS.AWAITING_APPROVAL, IS.ESCALATED, IS.EXHAUSTED}),
    # FILLED from AWAITING_APPROVAL / ESCALATED / EXHAUSTED: the coordinator accepted
    # an earlier counter-offer while the agent was preparing the next step.
    IS.AWAITING_APPROVAL: frozenset({IS.OFFERING, IS.ESCALATED, IS.FILLED}),
    IS.OFFERING: frozenset({IS.FILLED, IS.SEARCHING, IS.EXHAUSTED, IS.ESCALATED}),
    IS.EXHAUSTED: frozenset({IS.ESCALATED, IS.FILLED}),
    # SEARCHING: the coordinator takes over an escalation (e.g. model down) by picking the visit.
    IS.ESCALATED: frozenset({IS.FILLED, IS.SEARCHING}),
    IS.FILLED: frozenset(),
}

OPEN_OFFER_STATUSES = frozenset({OS.DRAFT, OS.APPROVED, OS.SENT, OS.COUNTERED})

OFFER_TRANSITIONS: dict[OfferStatus, frozenset[OfferStatus]] = {
    OS.DRAFT: frozenset({OS.APPROVED, OS.SUPERSEDED}),
    OS.APPROVED: frozenset({OS.SENT, OS.SUPERSEDED}),
    OS.SENT: frozenset({OS.ACCEPTED, OS.DECLINED, OS.COUNTERED, OS.EXPIRED, OS.SUPERSEDED}),
    # Counters are never auto-accepted: only the coordinator moves them on.
    OS.COUNTERED: frozenset({OS.ACCEPTED, OS.DECLINED, OS.SUPERSEDED}),
    OS.ACCEPTED: frozenset(),
    OS.DECLINED: frozenset(),
    OS.EXPIRED: frozenset(),
    OS.SUPERSEDED: frozenset(),
}

VISIT_TRANSITIONS: dict[VisitStatus, frozenset[VisitStatus]] = {
    VS.SCHEDULED: frozenset({VS.OPEN, VS.IN_PROGRESS, VS.CANCELLED}),
    VS.OPEN: frozenset({VS.FILLED, VS.CANCELLED}),
    VS.FILLED: frozenset({VS.OPEN, VS.IN_PROGRESS, VS.CANCELLED}),
    VS.IN_PROGRESS: frozenset({VS.DONE}),
    VS.DONE: frozenset(),
    VS.CANCELLED: frozenset(),
}


def _check(kind: str, obj_id: int | None, table: dict, frm: object, to: object) -> None:
    if to not in table[frm]:
        raise IllegalTransition(kind, obj_id, str(frm), str(to))


def _incident(inc: Incident, to: IncidentStatus) -> Incident:
    _check("incident", inc.id, INCIDENT_TRANSITIONS, inc.status, to)
    inc.status = to
    return inc


def _offer(offer: Offer, to: OfferStatus) -> Offer:
    _check("offer", offer.id, OFFER_TRANSITIONS, offer.status, to)
    offer.status = to
    return offer


def _visit(visit: Visit, to: VisitStatus) -> Visit:
    _check("visit", visit.id, VISIT_TRANSITIONS, visit.status, to)
    visit.status = to
    return visit


# ---------------------------------------------------------------- incidents


def incident_needs_confirmation(inc: Incident) -> Incident:
    return _incident(inc, IS.NEEDS_CONFIRMATION)


def incident_start_search(inc: Incident, visit_id: int | None = None) -> Incident:
    """Confident parse / coordinator confirmed (pass visit_id), or next batch (omit it)."""
    target = visit_id if visit_id is not None else inc.visit_id
    if target is None:
        raise IllegalTransition("incident", inc.id, str(inc.status), "SEARCHING (no visit)")
    if inc.status == IS.ESCALATED:
        inc.escalation_reason = None  # a human took over; the timeline keeps the history
    _incident(inc, IS.SEARCHING)
    inc.visit_id = target
    return inc


def incident_await_approval(inc: Incident) -> Incident:
    _incident(inc, IS.AWAITING_APPROVAL)
    inc.current_batch += 1
    return inc


def incident_start_offering(inc: Incident) -> Incident:
    return _incident(inc, IS.OFFERING)


def incident_filled(inc: Incident) -> Incident:
    return _incident(inc, IS.FILLED)


def incident_exhausted(inc: Incident) -> Incident:
    return _incident(inc, IS.EXHAUSTED)


def incident_escalate(inc: Incident, reason: str) -> Incident:
    # Escalating something already escalated is a no-op, not an error: jobs can race.
    if inc.status == IS.ESCALATED:
        return inc
    _incident(inc, IS.ESCALATED)
    inc.escalation_reason = reason
    return inc


# ---------------------------------------------------------------- offers


def offer_approve(offer: Offer, edited_text: str | None = None) -> Offer:
    _offer(offer, OS.APPROVED)
    if edited_text is not None:
        offer.draft_text = edited_text
    return offer


def offer_sent(offer: Offer, now: datetime, expires_at: datetime) -> Offer:
    _offer(offer, OS.SENT)
    offer.sent_at = now
    offer.expires_at = expires_at
    return offer


def offer_accept(offer: Offer, now: datetime) -> Offer:
    _offer(offer, OS.ACCEPTED)
    offer.responded_at = now
    offer.needs_review = False
    return offer


def offer_decline(offer: Offer, now: datetime, summary: str | None = None) -> Offer:
    _offer(offer, OS.DECLINED)
    offer.responded_at = now
    offer.needs_review = False
    if summary is not None:
        offer.reply_summary = summary
    return offer


def offer_counter(
    offer: Offer, now: datetime, counter_time: str | None, summary: str | None
) -> Offer:
    _offer(offer, OS.COUNTERED)
    offer.responded_at = now
    offer.counter_time = counter_time
    offer.reply_summary = summary
    offer.needs_review = True
    return offer


def offer_flag_for_review(offer: Offer, summary: str) -> Offer:
    """QUESTION / UNCLEAR: no state change, a human has to read it."""
    if offer.status not in (OS.SENT, OS.COUNTERED):
        raise IllegalTransition("offer", offer.id, str(offer.status), "needs_review")
    offer.needs_review = True
    offer.reply_summary = summary
    return offer


def offer_expire(offer: Offer) -> Offer:
    return _offer(offer, OS.EXPIRED)


def offer_supersede(offer: Offer) -> Offer:
    _offer(offer, OS.SUPERSEDED)
    offer.needs_review = False
    return offer


# ---------------------------------------------------------------- visits


def visit_open(visit: Visit) -> Visit:
    """A call-off or no-show: the slot is open and nobody holds it."""
    _visit(visit, VS.OPEN)
    visit.caregiver_id = None
    return visit


def visit_fill(visit: Visit, caregiver_id: int) -> Visit:
    _visit(visit, VS.FILLED)
    visit.caregiver_id = caregiver_id
    return visit


def visit_clock_in(visit: Visit, now: datetime) -> Visit:
    _visit(visit, VS.IN_PROGRESS)
    visit.clock_in_at = now
    return visit


def visit_done(visit: Visit) -> Visit:
    return _visit(visit, VS.DONE)


def visit_cancel(visit: Visit) -> Visit:
    return _visit(visit, VS.CANCELLED)
