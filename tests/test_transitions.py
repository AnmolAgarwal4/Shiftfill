"""M3: the state machines reject illegal transitions."""

import pytest

from app.domain import transitions as t
from app.models import Incident, IncidentStatus, Offer, OfferStatus, Visit, VisitStatus
from tests.conftest import T0

IS, OS, VS = IncidentStatus, OfferStatus, VisitStatus


def inc(status: IncidentStatus, visit_id: int | None = 1) -> Incident:
    return Incident(id=1, status=status, visit_id=visit_id, current_batch=0)


def offer(status: OfferStatus) -> Offer:
    return Offer(id=1, status=status, needs_review=False)


def visit(status: VisitStatus, caregiver_id: int | None = 7) -> Visit:
    return Visit(id=1, status=status, caregiver_id=caregiver_id)


def test_happy_path_incident():
    i = inc(IS.RECEIVED, visit_id=None)
    t.incident_start_search(i, visit_id=5)
    assert i.visit_id == 5
    t.incident_await_approval(i)
    assert i.current_batch == 1
    t.incident_start_offering(i)
    t.incident_filled(i)
    assert i.status == IS.FILLED


def test_needs_confirmation_path():
    i = inc(IS.RECEIVED, visit_id=None)
    t.incident_needs_confirmation(i)
    with pytest.raises(t.IllegalTransition):
        t.incident_start_search(i)  # no visit chosen yet
    t.incident_start_search(i, visit_id=3)
    assert i.status == IS.SEARCHING


def test_next_batch_and_exhaustion():
    i = inc(IS.OFFERING)
    t.incident_start_search(i)
    t.incident_exhausted(i)
    t.incident_escalate(i, "EXHAUSTED")
    assert (i.status, i.escalation_reason) == (IS.ESCALATED, "EXHAUSTED")


def test_escalate_is_idempotent():
    i = inc(IS.SEARCHING)
    t.incident_escalate(i, "NO_CANDIDATES")
    t.incident_escalate(i, "SOMETHING_ELSE")
    assert i.escalation_reason == "NO_CANDIDATES"


@pytest.mark.parametrize(
    ("frm", "fn"),
    [
        (IS.RECEIVED, t.incident_filled),
        (IS.RECEIVED, t.incident_start_offering),
        (IS.SEARCHING, t.incident_start_offering),
        (IS.FILLED, t.incident_start_offering),
        (IS.FILLED, t.incident_needs_confirmation),
        (IS.AWAITING_APPROVAL, t.incident_exhausted),
    ],
)
def test_illegal_incident_transitions(frm, fn):
    i = inc(frm)
    with pytest.raises(t.IllegalTransition):
        fn(i)
    assert i.status == frm  # unchanged


def test_filled_incident_cannot_escalate():
    with pytest.raises(t.IllegalTransition):
        t.incident_escalate(inc(IS.FILLED), "x")


def test_offer_happy_path_and_fields():
    o = offer(OS.DRAFT)
    t.offer_approve(o, edited_text="edited")
    assert o.draft_text == "edited"
    t.offer_sent(o, T0, T0)
    assert o.sent_at == T0
    t.offer_accept(o, T0)
    assert o.status == OS.ACCEPTED and o.responded_at == T0


def test_offer_cannot_skip_approval():
    with pytest.raises(t.IllegalTransition):
        t.offer_sent(offer(OS.DRAFT), T0, T0)


def test_offer_counter_is_never_terminal_without_coordinator():
    o = offer(OS.SENT)
    t.offer_counter(o, T0, "10:00", "can do 10")
    assert o.needs_review and o.counter_time == "10:00"
    with pytest.raises(t.IllegalTransition):
        t.offer_expire(o)  # counters don't time out silently
    t.offer_accept(o, T0)
    assert not o.needs_review


@pytest.mark.parametrize("terminal", [OS.ACCEPTED, OS.DECLINED, OS.EXPIRED, OS.SUPERSEDED])
def test_terminal_offers_stay_terminal(terminal):
    for fn in (t.offer_supersede, t.offer_expire):
        with pytest.raises(t.IllegalTransition):
            fn(offer(terminal))
    with pytest.raises(t.IllegalTransition):
        t.offer_accept(offer(terminal), T0)


def test_flag_for_review_only_on_live_offer():
    o = offer(OS.SENT)
    t.offer_flag_for_review(o, "asked about parking")
    assert o.status == OS.SENT and o.needs_review
    with pytest.raises(t.IllegalTransition):
        t.offer_flag_for_review(offer(OS.EXPIRED), "x")


def test_visit_transitions():
    v = visit(VS.SCHEDULED)
    t.visit_open(v)
    assert v.caregiver_id is None and v.status == VS.OPEN
    t.visit_fill(v, 9)
    assert v.caregiver_id == 9
    t.visit_clock_in(v, T0)
    t.visit_done(v)
    with pytest.raises(t.IllegalTransition):
        t.visit_open(v)
    with pytest.raises(t.IllegalTransition):
        t.visit_fill(visit(VS.SCHEDULED), 2)  # can't fill a slot nobody vacated


def test_every_state_has_a_transition_entry():
    assert set(t.INCIDENT_TRANSITIONS) == set(IS)
    assert set(t.OFFER_TRANSITIONS) == set(OS)
    assert set(t.VISIT_TRANSITIONS) == set(VS)
