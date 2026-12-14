"""Seed is deterministic and every eval expectation points at a real visit."""

import json
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from app.models import Caregiver, Visit
from evals.run import EVAL_WEEK, load, resolve_visit
from scripts.seed import seed


async def _snapshot(session):
    rows = (
        await session.execute(
            select(Visit.client_id, Visit.caregiver_id, Visit.start_at, Visit.end_at).order_by(
                Visit.id
            )
        )
    ).all()
    return [tuple(r) for r in rows]


async def test_seed_is_deterministic_and_respects_constraints(session):
    counts = await seed(session, EVAL_WEEK)
    assert counts["caregivers"] == 40 and counts["clients"] == 25 and counts["visits"] > 90
    first = await _snapshot(session)
    await seed(session, EVAL_WEEK)
    assert await _snapshot(session) == first
    # No caregiver over their weekly cap.
    hours = (
        await session.execute(
            select(
                Visit.caregiver_id,
                func.sum(func.extract("epoch", Visit.end_at - Visit.start_at)) / 3600,
            ).group_by(Visit.caregiver_id)
        )
    ).all()
    caps = {c.id: c.max_weekly_hours for c in (await session.scalars(select(Caregiver))).all()}
    assert all(h <= caps[cg] for cg, h in hours)


async def test_eval_expectations_resolve(session):
    await seed(session, EVAL_WEEK)
    tz = ZoneInfo("America/New_York")
    rows = load("calloffs.jsonl", None)
    assert 40 <= len(rows) <= 60
    for row in rows:
        if isinstance(row["expected"], dict):
            await resolve_visit(session, row["expected"], tz)
        else:
            assert row["expected"] in ("AMBIGUOUS", "NOT_CALLOFF")
    phones = {c.phone for c in (await session.scalars(select(Caregiver))).all()}
    assert all(r["from_phone"] in phones for r in rows if r["from_phone"])


def test_reply_dataset_labels():
    rows = [json.loads(x) for x in Path("evals/data/replies.jsonl").read_text().splitlines()]
    assert len(rows) >= 40
    assert {r["expected"] for r in rows} == {"ACCEPT", "DECLINE", "COUNTER", "QUESTION", "UNCLEAR"}
