"""M2: matching engine. Pure functions, no DB."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.domain.matching import (
    CaregiverInfo,
    ClientInfo,
    Exclusion,
    MatchConfig,
    Schedule,
    VisitInfo,
    hard_filter_reasons,
    haversine_km,
    is_eligible,
    overlaps,
    rank_candidates,
    score_candidate,
    week_bounds,
)

START = datetime(2026, 1, 7, 14, 0, tzinfo=UTC)  # Wed 09:00 New York
VISIT = VisitInfo(id=1, start_at=START, end_at=START + timedelta(hours=4))
CLIENT = ClientInfo(id=1, lat=40.76, lng=-73.92)
NY = ZoneInfo("America/New_York")


def cg(i: int, **kw: object) -> CaregiverInfo:
    base: dict[str, object] = dict(
        id=i,
        name=f"CG{i}",
        lat=40.76,
        lng=-73.92,
        gender="F",
        skills=frozenset(),
        languages=frozenset({"en"}),
    )
    base.update(kw)
    return CaregiverInfo(**base)  # type: ignore[arg-type]


# ------------------------------------------------------------ hard filters


def test_inactive_is_excluded():
    assert hard_filter_reasons(VISIT, CLIENT, cg(1, active=False), Schedule()) == [
        Exclusion.INACTIVE
    ]


def test_missing_one_skill_is_excluded():
    client = ClientInfo(id=1, lat=0, lng=0, required_skills=frozenset({"hoyer_lift", "dementia"}))
    assert Exclusion.MISSING_SKILL in hard_filter_reasons(
        VISIT, client, cg(1, skills=frozenset({"hoyer_lift"})), Schedule()
    )
    assert is_eligible(
        VISIT, client, cg(1, skills=frozenset({"hoyer_lift", "dementia", "bathing"})), Schedule()
    )


def test_no_required_skills_means_anyone_qualifies():
    assert is_eligible(VISIT, CLIENT, cg(1), Schedule())


@pytest.mark.parametrize(
    ("offset_h", "dur_h", "expected"),
    [
        (-2, 2, False),  # ends exactly when ours starts
        (4, 1, False),  # starts exactly when ours ends
        (-1, 2, True),  # overlaps the start
        (3, 2, True),  # overlaps the end
        (1, 1, True),  # inside
        (-1, 10, True),  # covers
    ],
)
def test_overlap_boundaries(offset_h, dur_h, expected):
    s = START + timedelta(hours=offset_h)
    busy = Schedule(busy=((s, s + timedelta(hours=dur_h)),))
    assert (Exclusion.OVERLAP in hard_filter_reasons(VISIT, CLIENT, cg(1), busy)) is expected
    assert overlaps(VISIT.start_at, VISIT.end_at, s, s + timedelta(hours=dur_h)) is expected


def test_overtime_exactly_at_limit_is_allowed():
    # 36h worked + 4h visit = 40h = max_weekly_hours -> allowed
    assert is_eligible(VISIT, CLIENT, cg(1), Schedule(hours_this_week=36))


def test_overtime_just_over_limit_is_excluded():
    assert hard_filter_reasons(VISIT, CLIENT, cg(1), Schedule(hours_this_week=36.25)) == [
        Exclusion.OVERTIME
    ]


def test_overtime_float_noise_does_not_exclude():
    hours = sum([0.1] * 360)  # 35.99999... or 36.0000001 depending on float rounding
    assert is_eligible(VISIT, CLIENT, cg(1), Schedule(hours_this_week=hours))


def test_overtime_respects_per_caregiver_cap():
    assert not is_eligible(VISIT, CLIENT, cg(1, max_weekly_hours=20), Schedule(hours_this_week=17))
    assert is_eligible(VISIT, CLIENT, cg(1, max_weekly_hours=20), Schedule(hours_this_week=16))


def test_overtime_can_be_allowed_by_config():
    assert is_eligible(
        VISIT, CLIENT, cg(1), Schedule(hours_this_week=60), MatchConfig(allow_overtime=True)
    )


def test_gender_preference():
    client = ClientInfo(id=1, lat=0, lng=0, gender_pref="F")
    assert is_eligible(VISIT, client, cg(1, gender="F"), Schedule())
    assert is_eligible(VISIT, client, cg(1, gender="f"), Schedule())
    assert hard_filter_reasons(VISIT, client, cg(1, gender="M"), Schedule()) == [
        Exclusion.GENDER_PREF
    ]


def test_all_reasons_are_reported():
    client = ClientInfo(id=1, lat=0, lng=0, gender_pref="M", required_skills=frozenset({"x"}))
    reasons = hard_filter_reasons(
        VISIT,
        client,
        cg(1, active=False),
        Schedule(busy=((START, START + timedelta(hours=1)),), hours_this_week=40),
    )
    assert set(reasons) == set(Exclusion) - {Exclusion.ALREADY_OFFERED}


# ------------------------------------------------------------ soft score


def test_haversine_known_distance():
    # Manhattan (Times Sq) -> JFK is ~21-22 km as the crow flies.
    assert 20 < haversine_km(40.758, -73.9855, 40.6413, -73.7781) < 23
    assert haversine_km(1, 1, 1, 1) == 0


def test_distance_ordering():
    near = cg(1, lat=40.761, lng=-73.921)
    far = cg(2, lat=40.85, lng=-73.80)
    very_far = cg(3, lat=41.5, lng=-73.0)  # > cutoff: 0 distance points, still eligible
    res = rank_candidates(VISIT, CLIENT, [very_far, far, near], {}, {})
    assert [c.caregiver_id for c in res.candidates] == [1, 2, 3]
    assert res.candidates[2].breakdown["distance"] == 0


def test_history_bonus_beats_small_distance_gap():
    near_stranger = cg(1, lat=40.761, lng=-73.921)
    known = cg(2, lat=40.80, lng=-73.95)  # a few km further away
    res = rank_candidates(VISIT, CLIENT, [near_stranger, known], {}, {2: 3})
    assert [c.caregiver_id for c in res.candidates] == [2, 1]
    assert res.candidates[0].breakdown["history"] == 25 + 3


def test_history_bonus_is_capped():
    _, b5, _ = score_candidate(VISIT, CLIENT, cg(1), Schedule(), 5)
    _, b50, _ = score_candidate(VISIT, CLIENT, cg(1), Schedule(), 50)
    assert b5["history"] == b50["history"] == 30


def test_language_bonus():
    client = ClientInfo(id=1, lat=40.76, lng=-73.92, language_pref="hi")
    res = rank_candidates(VISIT, client, [cg(1), cg(2, languages=frozenset({"en", "hi"}))], {}, {})
    assert res.candidates[0].caregiver_id == 2
    assert res.candidates[0].breakdown["language"] == 15
    assert res.candidates[1].breakdown["language"] == 0


def test_hours_remaining_spreads_work():
    res = rank_candidates(
        VISIT,
        CLIENT,
        [cg(1), cg(2)],
        {1: Schedule(hours_this_week=30), 2: Schedule(hours_this_week=0)},
        {},
    )
    assert [c.caregiver_id for c in res.candidates] == [2, 1]
    assert res.candidates[0].breakdown["hours_remaining"] == 9.0  # 36/40 * 10


def test_breakdown_sums_to_score():
    res = rank_candidates(VISIT, CLIENT, [cg(1, lat=40.8)], {}, {1: 2})
    c = res.candidates[0]
    assert c.score == pytest.approx(sum(c.breakdown.values()), abs=0.02)


# ------------------------------------------------------------ ranking


def test_rank_excludes_and_explains():
    client = ClientInfo(id=1, lat=40.76, lng=-73.92, required_skills=frozenset({"hoyer_lift"}))
    ok = cg(1, skills=frozenset({"hoyer_lift"}))
    no_skill = cg(2)
    busy = cg(3, skills=frozenset({"hoyer_lift"}))
    res = rank_candidates(
        VISIT,
        client,
        [ok, no_skill, busy],
        {3: Schedule(busy=((START, START + timedelta(hours=1)),))},
        {},
    )
    assert [c.caregiver_id for c in res.candidates] == [1]
    assert res.excluded == {2: [Exclusion.MISSING_SKILL], 3: [Exclusion.OVERLAP]}


def test_rank_top_n_and_exclude_ids():
    pool = [cg(i, lat=40.76 + i * 0.001) for i in range(1, 16)]
    res = rank_candidates(VISIT, CLIENT, pool, {}, {}, MatchConfig(top_n=10), exclude_ids=[1, 2])
    assert len(res.candidates) == 10
    assert [c.caregiver_id for c in res.candidates][:3] == [3, 4, 5]
    assert res.excluded[1] == [Exclusion.ALREADY_OFFERED]


def test_ties_break_deterministically_by_id():
    res = rank_candidates(VISIT, CLIENT, [cg(9), cg(4), cg(7)], {}, {})
    assert [c.caregiver_id for c in res.candidates] == [4, 7, 9]


def test_empty_pool():
    assert rank_candidates(VISIT, CLIENT, [], {}, {}).candidates == []


# ------------------------------------------------------------ week bounds


def test_week_bounds_monday_start_in_agency_tz():
    # Sunday 23:30 New York is still the previous week, even though it's Monday in UTC.
    sunday_night = datetime(2026, 1, 12, 4, 30, tzinfo=UTC)
    start, end = week_bounds(sunday_night, "America/New_York")
    start, end = start.astimezone(NY), end.astimezone(NY)
    assert start.isoformat() == "2026-01-05T00:00:00-05:00"
    assert end.isoformat() == "2026-01-12T00:00:00-05:00"


def test_week_bounds_across_dst_change():
    # US DST starts Sun 2026-03-08; the week of Mar 2 is 167 real hours long.
    start, end = week_bounds(datetime(2026, 3, 4, 12, tzinfo=UTC), "America/New_York")
    assert (end - start) == timedelta(hours=167)
    assert start.astimezone(NY).isoformat() == "2026-03-02T00:00:00-05:00"
    assert end.astimezone(NY).isoformat() == "2026-03-09T00:00:00-04:00"
