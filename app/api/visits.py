"""Schedule, caregivers, and dev helpers (clock-in, run the monitor/expiry now)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agent import orchestrator as wf
from app.api.common import get_wf_deps, visit_out
from app.api.schemas import VisitOut
from app.db import get_session
from app.domain import transitions as t
from app.models import Caregiver, Offer, OfferStatus, Visit

router = APIRouter(tags=["visits"])


@router.get("/visits", response_model=list[VisitOut])
async def list_visits(
    date: date | None = None,
    session: AsyncSession = Depends(get_session),
    deps: wf.Deps = Depends(get_wf_deps),
) -> list[VisitOut]:
    tz = ZoneInfo(deps.settings.agency_timezone)
    day = date or deps.now().astimezone(tz).date()
    lo = datetime(day.year, day.month, day.day, tzinfo=tz)
    rows = (
        await session.scalars(
            select(Visit)
            .options(selectinload(Visit.client), selectinload(Visit.caregiver))
            .where(Visit.start_at >= lo, Visit.start_at < lo + timedelta(days=1))
            .order_by(Visit.start_at, Visit.id)
        )
    ).all()
    return [visit_out(v) for v in rows]


@router.get("/caregivers")
async def list_caregivers(session: AsyncSession = Depends(get_session)) -> list[dict[str, Any]]:
    rows = (await session.scalars(select(Caregiver).order_by(Caregiver.name))).all()
    return [
        {
            "id": c.id,
            "name": c.name,
            "phone": c.phone,
            "skills": c.skills,
            "language": c.language,
            "active": c.active,
        }
        for c in rows
    ]


@router.post("/visits/{visit_id}/clock-in", response_model=VisitOut)
async def clock_in(
    visit_id: int,
    session: AsyncSession = Depends(get_session),
    deps: wf.Deps = Depends(get_wf_deps),
) -> VisitOut:
    v = await session.scalar(
        select(Visit)
        .options(selectinload(Visit.client), selectinload(Visit.caregiver))
        .where(Visit.id == visit_id)
    )
    if v is None:
        raise HTTPException(404, "visit not found")
    try:
        t.visit_clock_in(v, deps.now())
    except t.IllegalTransition as e:
        raise HTTPException(409, str(e)) from e
    await session.commit()
    return visit_out(v)


@router.post("/dev/run-monitor")
async def run_monitor(
    session: AsyncSession = Depends(get_session), deps: wf.Deps = Depends(get_wf_deps)
) -> dict[str, list[int]]:
    """Run the clock-in monitor now (it also runs every minute in the worker)."""
    return {"incident_ids": await wf.clock_in_monitor(session, deps)}


@router.post("/dev/expire-offers/{incident_id}")
async def expire_now(
    incident_id: int,
    session: AsyncSession = Depends(get_session),
    deps: wf.Deps = Depends(get_wf_deps),
) -> dict[str, list[int]]:
    """Demo helper: expire this incident's SENT offers now instead of waiting 10 minutes."""
    ids = list(
        (
            await session.scalars(
                select(Offer.id).where(
                    Offer.incident_id == incident_id, Offer.status == OfferStatus.SENT
                )
            )
        ).all()
    )
    for oid in ids:
        o = await session.get_one(Offer, oid)
        o.expires_at = deps.now()
        await session.commit()
        await wf.expire_offer(session, deps, oid)
    return {"expired": ids}
