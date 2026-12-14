"""Loads matching inputs from Postgres and calls the pure matching functions."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.domain.matching import (
    CaregiverInfo,
    ClientInfo,
    MatchConfig,
    RankResult,
    Schedule,
    VisitInfo,
    hard_filter_reasons,
    overlaps,
    rank_candidates,
    week_bounds,
)
from app.models import Caregiver, Client, ClientCaregiverHistory, Visit, VisitStatus

LIVE_STATUSES = (
    VisitStatus.SCHEDULED,
    VisitStatus.FILLED,
    VisitStatus.IN_PROGRESS,
    VisitStatus.DONE,
)


def to_visit_info(v: Visit) -> VisitInfo:
    return VisitInfo(id=v.id, start_at=v.start_at, end_at=v.end_at)


def to_client_info(c: Client) -> ClientInfo:
    return ClientInfo(
        id=c.id,
        lat=c.lat,
        lng=c.lng,
        required_skills=frozenset(c.required_skills or ()),
        language_pref=c.language_pref,
        gender_pref=c.gender_pref,
    )


def to_caregiver_info(c: Caregiver) -> CaregiverInfo:
    return CaregiverInfo(
        id=c.id,
        name=c.name,
        lat=c.lat,
        lng=c.lng,
        gender=c.gender,
        skills=frozenset(c.skills or ()),
        languages=frozenset(c.language or ()),
        max_weekly_hours=c.max_weekly_hours,
        active=c.active,
    )


def match_config(settings: Settings | None = None) -> MatchConfig:
    s = settings or get_settings()
    return MatchConfig(top_n=s.max_candidates)


async def load_schedules(
    session: AsyncSession,
    visit: Visit,
    caregiver_ids: Sequence[int] | None = None,
    settings: Settings | None = None,
) -> dict[int, Schedule]:
    """Busy intervals overlapping the visit and hours worked in the visit's week."""
    s = settings or get_settings()
    wk_start, wk_end = week_bounds(visit.start_at, s.agency_timezone, s.week_start_day)
    lo = min(wk_start, visit.start_at)
    hi = max(wk_end, visit.end_at)

    q = select(Visit.caregiver_id, Visit.start_at, Visit.end_at).where(
        Visit.caregiver_id.is_not(None),
        Visit.status.in_(LIVE_STATUSES),
        Visit.id != visit.id,
        Visit.start_at < hi,
        Visit.end_at > lo,
    )
    if caregiver_ids is not None:
        q = q.where(Visit.caregiver_id.in_(caregiver_ids))

    busy: dict[int, list[tuple[datetime, datetime]]] = defaultdict(list)
    hours: dict[int, float] = defaultdict(float)
    for cg_id, start, end in (await session.execute(q)).all():
        assert cg_id is not None  # filtered in the query
        if overlaps(visit.start_at, visit.end_at, start, end):
            busy[cg_id].append((start, end))
        # Count the part of each visit that falls inside the overtime week.
        a, b = max(start, wk_start), min(end, wk_end)
        if b > a:
            hours[cg_id] += (b - a).total_seconds() / 3600
    ids = set(busy) | set(hours)
    return {i: Schedule(busy=tuple(busy[i]), hours_this_week=hours[i]) for i in ids}


async def load_history(session: AsyncSession, client_id: int) -> dict[int, int]:
    rows = await session.execute(
        select(ClientCaregiverHistory.caregiver_id, ClientCaregiverHistory.visit_count).where(
            ClientCaregiverHistory.client_id == client_id
        )
    )
    return {cg: n for cg, n in rows.all()}


async def rank_for_visit(
    session: AsyncSession,
    visit_id: int,
    exclude_ids: Sequence[int] = (),
    settings: Settings | None = None,
) -> RankResult:
    visit = await session.get_one(Visit, visit_id)
    client = await session.get_one(Client, visit.client_id)
    caregivers = (await session.scalars(select(Caregiver).order_by(Caregiver.id))).all()
    schedules = await load_schedules(session, visit, settings=settings)
    history = await load_history(session, client.id)
    return rank_candidates(
        to_visit_info(visit),
        to_client_info(client),
        [to_caregiver_info(c) for c in caregivers],
        schedules,
        history,
        match_config(settings),
        exclude_ids=exclude_ids,
    )


async def eligibility_problems(
    session: AsyncSession, visit: Visit, caregiver_id: int, settings: Settings | None = None
) -> list[str]:
    """Re-run the hard filters for one caregiver (used inside the accept transaction)."""
    client = await session.get_one(Client, visit.client_id)
    caregiver = await session.get_one(Caregiver, caregiver_id)
    schedules = await load_schedules(session, visit, [caregiver_id], settings)
    reasons = hard_filter_reasons(
        to_visit_info(visit),
        to_client_info(client),
        to_caregiver_info(caregiver),
        schedules.get(caregiver_id, Schedule()),
        match_config(settings),
    )
    return [str(r) for r in reasons]
