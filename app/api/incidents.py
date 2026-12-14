"""Incident and offer routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agent import orchestrator as wf
from app.api.common import get_wf_deps, visit_out
from app.api.schemas import (
    ApproveBody,
    ConfirmBody,
    EventOut,
    IncidentCreate,
    IncidentDetail,
    IncidentOut,
    OfferOut,
    ResolveCounterBody,
)
from app.db import get_session
from app.models import AgentEvent, Caregiver, Incident, IncidentStatus, Offer, Visit

router = APIRouter(tags=["incidents"])

ATTENTION = {
    IncidentStatus.NEEDS_CONFIRMATION,
    IncidentStatus.AWAITING_APPROVAL,
    IncidentStatus.ESCALATED,
}


async def _needs_review_ids(session: AsyncSession) -> set[int]:
    return set(
        (await session.scalars(select(Offer.incident_id).where(Offer.needs_review.is_(True)))).all()
    )


@router.post("/incidents", response_model=IncidentDetail, status_code=201)
async def create_incident(
    body: IncidentCreate,
    session: AsyncSession = Depends(get_session),
    deps: wf.Deps = Depends(get_wf_deps),
) -> IncidentDetail:
    inc = await wf.create_incident_from_text(session, deps, body.text)
    return await _detail(session, inc.id)


@router.get("/incidents", response_model=list[IncidentOut])
async def list_incidents(
    status: IncidentStatus | None = None,
    limit: int = 100,
    session: AsyncSession = Depends(get_session),
) -> list[IncidentOut]:
    q = select(Incident).order_by(Incident.created_at.desc(), Incident.id.desc()).limit(limit)
    if status:
        q = q.where(Incident.status == status)
    review = await _needs_review_ids(session)
    out = []
    for i in (await session.scalars(q)).all():
        o = IncidentOut.model_validate(i)
        o.needs_attention = i.status in ATTENTION or i.id in review
        out.append(o)
    return out


@router.get("/incidents/{incident_id}", response_model=IncidentDetail)
async def get_incident(
    incident_id: int, session: AsyncSession = Depends(get_session)
) -> IncidentDetail:
    return await _detail(session, incident_id)


@router.post("/incidents/{incident_id}/confirm", response_model=IncidentDetail)
async def confirm(
    incident_id: int,
    body: ConfirmBody,
    session: AsyncSession = Depends(get_session),
    deps: wf.Deps = Depends(get_wf_deps),
) -> IncidentDetail:
    try:
        await wf.confirm_incident(session, deps, incident_id, body.visit_id)
    except wf.WorkflowError as e:
        raise HTTPException(409, str(e)) from e
    return await _detail(session, incident_id)


@router.post("/incidents/{incident_id}/approve-batch", response_model=IncidentDetail)
async def approve_batch(
    incident_id: int,
    body: ApproveBody,
    session: AsyncSession = Depends(get_session),
    deps: wf.Deps = Depends(get_wf_deps),
) -> IncidentDetail:
    try:
        await wf.approve_batch(session, deps, incident_id, body.edits, body.offer_ids)
    except wf.WorkflowError as e:
        raise HTTPException(409, str(e)) from e
    return await _detail(session, incident_id)


@router.post("/offers/{offer_id}/resolve-counter")
async def resolve_counter(
    offer_id: int,
    body: ResolveCounterBody,
    session: AsyncSession = Depends(get_session),
    deps: wf.Deps = Depends(get_wf_deps),
) -> dict[str, object]:
    try:
        return await wf.resolve_counter(
            session, deps, offer_id, body.accept, body.new_start_at, body.new_end_at
        )
    except wf.WorkflowError as e:
        raise HTTPException(409, str(e)) from e


async def _detail(session: AsyncSession, incident_id: int) -> IncidentDetail:
    session.expire_all()
    inc = await session.get(Incident, incident_id)
    if inc is None:
        raise HTTPException(404, "incident not found")
    d = IncidentDetail.model_validate(inc)
    if inc.visit_id:
        v = await session.scalar(
            select(Visit)
            .options(selectinload(Visit.client), selectinload(Visit.caregiver))
            .where(Visit.id == inc.visit_id)
        )
        d.visit = visit_out(v) if v else None
    rows = (
        await session.execute(
            select(Offer, Caregiver)
            .join(Caregiver, Caregiver.id == Offer.caregiver_id)
            .where(Offer.incident_id == inc.id)
            .order_by(Offer.rank)
        )
    ).all()
    for offer, cg in rows:
        o = OfferOut.model_validate(offer)
        o.caregiver_name, o.caregiver_phone = cg.name, cg.phone
        d.offers.append(o)
    events = (
        await session.scalars(
            select(AgentEvent).where(AgentEvent.incident_id == inc.id).order_by(AgentEvent.id)
        )
    ).all()
    d.events = [EventOut.model_validate(e) for e in events]
    d.tokens_total = sum(e.tokens_in + e.tokens_out for e in events)
    d.llm_calls = sum(1 for e in events if e.model)
    d.needs_attention = inc.status in ATTENTION or any(o.needs_review for o in d.offers)
    return d
