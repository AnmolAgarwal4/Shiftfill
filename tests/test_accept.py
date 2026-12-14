"""M3: the accept transaction, including real concurrent accepts."""

import asyncio
from datetime import timedelta

from sqlalchemy import select

from app.domain.accept import AcceptOutcome, accept_offer
from app.models import (
    ClientCaregiverHistory,
    Incident,
    IncidentStatus,
    Offer,
    OfferStatus,
    Visit,
    VisitStatus,
)
from tests.conftest import T0, at, make_caregiver, make_client, make_visit
from tests.factories import make_incident, make_offer


async def _setup(session, n_caregivers=3):
    client = await make_client(session)
    visit = await make_visit(session, client, at(26))  # tomorrow
    cgs = [await make_caregiver(session) for _ in range(n_caregivers)]
    inc = await make_incident(session, visit)
    offers = [await make_offer(session, inc, c, rank=i + 1) for i, c in enumerate(cgs)]
    await session.commit()
    return visit, inc, cgs, offers


async def test_accept_fills_visit_and_supersedes_others(session):
    visit, inc, cgs, offers = await _setup(session)
    res = await accept_offer(session, offers[1].id, T0)
    assert res.outcome == AcceptOutcome.ACCEPTED

    await session.refresh(visit)
    await session.refresh(inc)
    statuses = [(await session.get(Offer, o.id)).status for o in offers]
    assert visit.status == VisitStatus.FILLED and visit.caregiver_id == cgs[1].id
    assert inc.status == IncidentStatus.FILLED
    assert statuses == [OfferStatus.SUPERSEDED, OfferStatus.ACCEPTED, OfferStatus.SUPERSEDED]
    hist = await session.get(ClientCaregiverHistory, (visit.client_id, cgs[1].id))
    assert hist is not None and hist.visit_count == 1


async def test_second_accept_after_fill_gets_already_filled(session):
    _, _, _, offers = await _setup(session)
    assert (await accept_offer(session, offers[0].id, T0)).won
    res = await accept_offer(session, offers[1].id, T0)
    assert res.outcome == AcceptOutcome.ALREADY_FILLED


async def test_two_caregivers_accept_at_the_same_moment_only_one_wins(session_factory):
    async with session_factory() as s:
        visit, inc, cgs, offers = await _setup(s, n_caregivers=5)

    async def accept(offer_id: int):
        async with session_factory() as s:
            return await accept_offer(s, offer_id, T0)

    # Run the same race many times over fresh data to shake out ordering luck.
    for _round in range(5):
        results = await asyncio.gather(*(accept(o.id) for o in offers))
        winners = [r for r in results if r.won]
        assert len(winners) == 1, results
        assert all(r.outcome == AcceptOutcome.ALREADY_FILLED for r in results if not r.won)

        async with session_factory() as s:
            v = await s.get_one(Visit, visit.id)
            assert v.caregiver_id == next(
                o.caregiver_id for o in offers if o.id == winners[0].offer_id
            )
            accepted = (
                await s.scalars(
                    select(Offer).where(
                        Offer.incident_id == inc.id, Offer.status == OfferStatus.ACCEPTED
                    )
                )
            ).all()
            assert len(accepted) == 1
            # Reset for another round.
            v.status, v.caregiver_id = VisitStatus.OPEN, None
            (await s.get_one(Incident, inc.id)).status = IncidentStatus.OFFERING
            for o in (await s.scalars(select(Offer).where(Offer.incident_id == inc.id))).all():
                o.status = OfferStatus.SENT
            await s.commit()


async def test_same_caregiver_accepting_two_overlapping_shifts_concurrently(session_factory):
    """Different visits -> different row locks. The exclusion constraint is the backstop."""
    async with session_factory() as s:
        cg = await make_caregiver(s)
        c1 = await make_client(s)
        c2 = await make_client(s, name="Ben Ortiz")
        v1 = await make_visit(s, c1, at(26), hours=3)
        v2 = await make_visit(s, c2, at(27), hours=3)
        o1 = await make_offer(s, await make_incident(s, v1), cg)
        o2 = await make_offer(s, await make_incident(s, v2), cg)
        await s.commit()

    async def accept(offer_id: int):
        async with session_factory() as s:
            return await accept_offer(s, offer_id, T0)

    results = await asyncio.gather(accept(o1.id), accept(o2.id))
    assert sum(r.won for r in results) == 1
    loser = next(r for r in results if not r.won)
    assert loser.outcome == AcceptOutcome.NO_LONGER_ELIGIBLE


async def test_accept_rechecks_eligibility(session):
    visit, _, cgs, offers = await _setup(session)
    # Since the offer went out, caregiver 0 picked up an overlapping visit elsewhere.
    other = await make_client(session, name="Other")
    await make_visit(session, other, visit.start_at, caregiver=cgs[0])
    await session.commit()
    res = await accept_offer(session, offers[0].id, T0)
    assert res.outcome == AcceptOutcome.NO_LONGER_ELIGIBLE
    assert "overlapping_visit" in res.detail
    await session.refresh(visit)
    assert visit.status == VisitStatus.OPEN


async def test_accept_rejects_offer_not_sent(session):
    client = await make_client(session)
    visit = await make_visit(session, client, at(26))
    cg = await make_caregiver(session)
    inc = await make_incident(session, visit, status=IncidentStatus.AWAITING_APPROVAL)
    o = await make_offer(session, inc, cg, status=OfferStatus.DRAFT)
    await session.commit()
    assert (await accept_offer(session, o.id, T0)).outcome == AcceptOutcome.OFFER_NOT_OPEN


async def test_countered_needs_coordinator_flag(session):
    visit, _, _, offers = await _setup(session)
    offers[0].status = OfferStatus.COUNTERED
    oid = offers[0].id
    await session.commit()
    assert (await accept_offer(session, oid, T0)).outcome == AcceptOutcome.OFFER_NOT_OPEN
    await session.refresh(visit)  # the refused accept rolled back, expiring loaded objects
    new = (visit.start_at + timedelta(hours=1), visit.end_at + timedelta(hours=1))
    res = await accept_offer(session, oid, T0, allow_countered=True, new_times=new)
    assert res.won
    await session.refresh(visit)
    assert visit.start_at == new[0]
