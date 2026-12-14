"""Matching engine: plain, deterministic code. No LLM. See docs/SPEC.md section 6.

Everything here is a pure function over plain dataclasses, so it is trivial to
test. `app/domain/matching_repo.py` loads these inputs from the database.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class VisitInfo:
    id: int
    start_at: datetime
    end_at: datetime

    @property
    def hours(self) -> float:
        return (self.end_at - self.start_at).total_seconds() / 3600


@dataclass(frozen=True)
class ClientInfo:
    id: int
    lat: float
    lng: float
    required_skills: frozenset[str] = frozenset()
    language_pref: str | None = None
    gender_pref: str | None = None


@dataclass(frozen=True)
class CaregiverInfo:
    id: int
    name: str
    lat: float
    lng: float
    gender: str
    skills: frozenset[str] = frozenset()
    languages: frozenset[str] = frozenset()
    max_weekly_hours: float = 40.0
    active: bool = True


@dataclass(frozen=True)
class Schedule:
    """A caregiver's other live visits that matter for this match."""

    busy: tuple[tuple[datetime, datetime], ...] = ()
    hours_this_week: float = 0.0


@dataclass(frozen=True)
class MatchConfig:
    top_n: int = 10
    # Overtime: US rules differ by state, so the weekly cap lives on the caregiver
    # (max_weekly_hours) and this flag lets an agency allow overtime entirely.
    allow_overtime: bool = False
    # Soft-score weights.
    distance_weight: float = 40.0
    distance_cutoff_km: float = 30.0
    history_weight: float = 25.0
    history_per_visit: float = 1.0
    history_cap_visits: int = 5
    language_weight: float = 15.0
    hours_remaining_weight: float = 10.0


class Exclusion(StrEnum):
    INACTIVE = "inactive"
    MISSING_SKILL = "missing_skill"
    OVERLAP = "overlapping_visit"
    OVERTIME = "overtime"
    GENDER_PREF = "gender_preference"
    ALREADY_OFFERED = "already_offered"


@dataclass(frozen=True)
class Candidate:
    caregiver_id: int
    name: str
    score: float
    breakdown: dict[str, float]
    distance_km: float
    hours_this_week: float


@dataclass
class RankResult:
    candidates: list[Candidate]
    excluded: dict[int, list[Exclusion]] = field(default_factory=dict)


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def overlaps(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    """Half-open intervals: a visit ending at 9:00 does not overlap one starting at 9:00.

    This matches Postgres' default tstzrange '[)' bounds used by the exclusion constraint.
    """
    return a_start < b_end and b_start < a_end


def week_bounds(at: datetime, tz: str, week_start_day: int = 0) -> tuple[datetime, datetime]:
    """The agency-local week (default Monday 00:00) containing `at`, returned in UTC.

    Returned in UTC on purpose: Python subtracts two datetimes that share a ZoneInfo
    as wall-clock time, which is wrong by an hour across a DST change.
    """
    local = at.astimezone(ZoneInfo(tz))
    days_back = (local.weekday() - week_start_day) % 7
    start_local = (local - timedelta(days=days_back)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    # Build the end from the calendar date, so DST weeks are still 7 local days.
    end_local = (start_local.replace(tzinfo=None) + timedelta(days=7)).replace(tzinfo=ZoneInfo(tz))
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


def hard_filter_reasons(
    visit: VisitInfo,
    client: ClientInfo,
    caregiver: CaregiverInfo,
    schedule: Schedule,
    config: MatchConfig = MatchConfig(),
) -> list[Exclusion]:
    """Every hard rule the caregiver fails. Empty list means eligible."""
    reasons: list[Exclusion] = []
    if not caregiver.active:
        reasons.append(Exclusion.INACTIVE)
    if not client.required_skills <= caregiver.skills:
        reasons.append(Exclusion.MISSING_SKILL)
    if any(overlaps(visit.start_at, visit.end_at, s, e) for s, e in schedule.busy):
        reasons.append(Exclusion.OVERLAP)
    if (
        not config.allow_overtime
        # Small epsilon so float arithmetic can't push "exactly at the limit" over it.
        and schedule.hours_this_week + visit.hours > caregiver.max_weekly_hours + 1e-9
    ):
        reasons.append(Exclusion.OVERTIME)
    if client.gender_pref and caregiver.gender.lower() != client.gender_pref.lower():
        reasons.append(Exclusion.GENDER_PREF)
    return reasons


def is_eligible(
    visit: VisitInfo,
    client: ClientInfo,
    caregiver: CaregiverInfo,
    schedule: Schedule,
    config: MatchConfig = MatchConfig(),
) -> bool:
    return not hard_filter_reasons(visit, client, caregiver, schedule, config)


def score_candidate(
    visit: VisitInfo,
    client: ClientInfo,
    caregiver: CaregiverInfo,
    schedule: Schedule,
    history_visits: int,
    config: MatchConfig = MatchConfig(),
) -> tuple[float, dict[str, float], float]:
    """Soft score (higher is better) with its breakdown, plus the distance in km."""
    km = haversine_km(caregiver.lat, caregiver.lng, client.lat, client.lng)
    distance = config.distance_weight * max(0.0, 1.0 - km / config.distance_cutoff_km)

    history = 0.0
    if history_visits > 0:
        history = config.history_weight + config.history_per_visit * min(
            history_visits, config.history_cap_visits
        )

    language = 0.0
    if client.language_pref and client.language_pref in caregiver.languages:
        language = config.language_weight

    remaining_after = max(0.0, caregiver.max_weekly_hours - schedule.hours_this_week - visit.hours)
    hours = (
        config.hours_remaining_weight * remaining_after / caregiver.max_weekly_hours
        if caregiver.max_weekly_hours > 0
        else 0.0
    )

    breakdown = {
        "distance": round(distance, 2),
        "history": round(history, 2),
        "language": round(language, 2),
        "hours_remaining": round(hours, 2),
    }
    return round(sum(breakdown.values()), 2), breakdown, km


def rank_candidates(
    visit: VisitInfo,
    client: ClientInfo,
    caregivers: Iterable[CaregiverInfo],
    schedules: Mapping[int, Schedule],
    history: Mapping[int, int],
    config: MatchConfig = MatchConfig(),
    exclude_ids: Sequence[int] = (),
) -> RankResult:
    """Hard filters, then soft score. Returns the top N plus why others were excluded.

    Ties break on caregiver id so the order is fully deterministic.
    """
    excluded: dict[int, list[Exclusion]] = {}
    scored: list[Candidate] = []
    skip = set(exclude_ids)

    for cg in caregivers:
        if cg.id in skip:
            excluded[cg.id] = [Exclusion.ALREADY_OFFERED]
            continue
        sched = schedules.get(cg.id, Schedule())
        reasons = hard_filter_reasons(visit, client, cg, sched, config)
        if reasons:
            excluded[cg.id] = reasons
            continue
        score, breakdown, km = score_candidate(
            visit, client, cg, sched, history.get(cg.id, 0), config
        )
        scored.append(
            Candidate(
                caregiver_id=cg.id,
                name=cg.name,
                score=score,
                breakdown=breakdown,
                distance_km=round(km, 2),
                hours_this_week=round(sched.hours_this_week, 2),
            )
        )

    scored.sort(key=lambda c: (-c.score, c.caregiver_id))
    return RankResult(candidates=scored[: config.top_n], excluded=excluded)
