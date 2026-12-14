"""Helpers that build an incident with offers in a given state."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Caregiver,
    Incident,
    IncidentSource,
    IncidentStatus,
    IncidentType,
    Offer,
    OfferStatus,
    Visit,
)


async def make_incident(
    session: AsyncSession,
    visit: Visit | None,
    status: IncidentStatus = IncidentStatus.OFFERING,
    **kw: object,
) -> Incident:
    inc = Incident(
        type=kw.pop("type", IncidentType.CALL_OFF),
        source=kw.pop("source", IncidentSource.COORDINATOR),
        raw_message=kw.pop("raw_message", "cant make it"),
        visit_id=visit.id if visit else None,
        status=status,
        current_batch=kw.pop("current_batch", 1),
        **kw,
    )
    session.add(inc)
    await session.flush()
    return inc


async def make_offer(
    session: AsyncSession,
    incident: Incident,
    caregiver: Caregiver,
    status: OfferStatus = OfferStatus.SENT,
    rank: int = 1,
    batch: int = 1,
) -> Offer:
    assert incident.visit_id is not None
    o = Offer(
        incident_id=incident.id,
        visit_id=incident.visit_id,
        caregiver_id=caregiver.id,
        rank=rank,
        batch=batch,
        score=50.0,
        score_breakdown_json={},
        draft_text="Hi, can you take a shift? Reply YES or NO",
        status=status,
    )
    session.add(o)
    await session.flush()
    return o
