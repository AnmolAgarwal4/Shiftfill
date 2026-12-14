"""Synthetic seed data: ~40 caregivers, ~25 clients, one week of visits.

Fixed random seed, so the same anchor week always produces identical data (evals rely on this).
All names, phones and addresses are invented. No real patient information.

    python -m scripts.seed                       # current week, past visits marked DONE
    python -m scripts.seed --week 2026-01-05     # a fixed week, everything SCHEDULED
"""

from __future__ import annotations

import argparse
import asyncio
import random
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import get_settings
from app.domain.matching import overlaps
from app.models import Caregiver, Client, ClientCaregiverHistory, Visit, VisitStatus

SEED = 20260105
TZ = ZoneInfo("America/New_York")

# (name, gender, languages, extra skills)  -- look-alike names are deliberate (evals).
CAREGIVERS = [
    ("Priya Sharma", "F", ["en", "hi"], ["dementia", "bathing"]),
    ("Priya Patel", "F", ["en", "hi", "gu"], ["bathing", "meal_prep"]),
    ("Maria Lopez", "F", ["en", "es"], ["hoyer_lift", "bathing"]),
    ("Mariah Lopes", "F", ["en", "pt"], ["companionship"]),
    ("John Okafor", "M", ["en"], ["hoyer_lift", "transfers", "mobility"]),
    ("Jon Baker", "M", ["en"], ["mobility"]),
    ("Sunita Verma", "F", ["en", "hi"], ["dementia", "feeding"]),
    ("Rahul Mehta", "M", ["en", "hi"], ["hoyer_lift", "transfers"]),
    ("Grace Kim", "F", ["en", "ko"], ["bathing", "meal_prep"]),
    ("Wei Chen", "F", ["en", "zh"], ["dementia", "companionship"]),
    ("Fatima Ali", "F", ["en", "ur", "hi"], ["bathing", "feeding"]),
    ("Carlos Ruiz", "M", ["en", "es"], ["hoyer_lift", "mobility"]),
    ("Ana Torres", "F", ["en", "es"], ["dementia", "bathing", "meal_prep"]),
    ("Daniel Joseph", "M", ["en", "ht"], ["transfers", "mobility"]),
    ("Marie Pierre", "F", ["en", "ht", "fr"], ["bathing", "companionship"]),
    ("Kavita Rao", "F", ["en", "hi", "kn"], ["dementia", "bathing", "hoyer_lift"]),
    ("Deepak Singh", "M", ["en", "hi", "pa"], ["transfers", "hoyer_lift"]),
    ("Linda Brown", "F", ["en"], ["bathing", "light_housekeeping"]),
    ("Patricia Green", "F", ["en"], ["meal_prep", "companionship"]),
    ("Michael Scott", "M", ["en"], ["mobility", "transfers"]),
    ("Aisha Bello", "F", ["en", "yo"], ["bathing", "dementia"]),
    ("Olga Ivanova", "F", ["en", "ru"], ["hoyer_lift", "bathing"]),
    ("Tenzin Dolma", "F", ["en", "bo"], ["companionship", "meal_prep"]),
    ("Rosa Martinez", "F", ["en", "es"], ["bathing", "feeding"]),
    ("Kwame Mensah", "M", ["en"], ["hoyer_lift", "transfers", "mobility"]),
    ("Neha Gupta", "F", ["en", "hi"], ["bathing", "meal_prep", "feeding"]),
    ("Anjali Desai", "F", ["en", "hi", "gu"], ["dementia", "companionship"]),
    ("Samuel Cohen", "M", ["en", "he"], ["mobility"]),
    ("Joy Thomas", "F", ["en", "ml"], ["bathing", "dementia"]),
    ("Lakshmi Iyer", "F", ["en", "ta", "hi"], ["feeding", "bathing"]),
    ("Hector Diaz", "M", ["en", "es"], ["transfers", "hoyer_lift"]),
    ("Yuki Tanaka", "F", ["en", "ja"], ["companionship"]),
    ("Esther Adeyemi", "F", ["en", "yo"], ["bathing", "meal_prep"]),
    ("Irina Petrova", "F", ["en", "ru"], ["dementia", "bathing"]),
    ("Arjun Nair", "M", ["en", "ml", "hi"], ["mobility", "transfers"]),
    ("Beatriz Silva", "F", ["en", "pt", "es"], ["bathing", "hoyer_lift"]),
    ("Nadia Haddad", "F", ["en", "ar"], ["meal_prep", "feeding"]),
    ("Tom Walsh", "M", ["en"], ["transfers"]),
    ("Gloria Mendez", "F", ["en", "es"], ["dementia", "feeding", "bathing"]),
    ("Pooja Reddy", "F", ["en", "te", "hi"], ["bathing", "companionship"]),
]

# (name, area, lat, lng, language_pref, gender_pref, required_skills)
CLIENTS = [
    ("Asha Rao", "Astoria", 40.7644, -73.9235, "hi", "F", ["dementia"]),
    ("Harold Rau", "Sunnyside", 40.7433, -73.9196, None, None, ["mobility"]),
    ("Dorothy Miller", "Park Slope", 40.6710, -73.9814, None, "F", ["bathing"]),
    ("Ramesh Iyer", "Jackson Heights", 40.7557, -73.8831, "hi", None, ["hoyer_lift"]),
    ("Carmen Vega", "Washington Heights", 40.8417, -73.9394, "es", "F", ["bathing"]),
    ("George Chen", "Flushing", 40.7675, -73.8331, "zh", None, ["dementia"]),
    ("Edith Wallace", "Upper West Side", 40.7870, -73.9754, None, None, ["meal_prep"]),
    ("Kamala Devi", "Richmond Hill", 40.6958, -73.8272, "hi", "F", ["feeding"]),
    ("Frank Russo", "Bensonhurst", 40.6040, -73.9966, None, None, ["hoyer_lift", "transfers"]),
    ("Mildred Jones", "Harlem", 40.8116, -73.9465, None, None, ["companionship"]),
    ("Jean Baptiste", "Flatbush", 40.6409, -73.9624, "ht", None, ["mobility"]),
    ("Sofia Hernandez", "Corona", 40.7450, -73.8642, "es", "F", ["bathing", "feeding"]),
    ("Irving Klein", "Forest Hills", 40.7196, -73.8448, None, "M", ["mobility"]),
    ("Lakshmi Narayan", "Jamaica", 40.7027, -73.7890, "hi", None, ["dementia", "bathing"]),
    ("Betty Coleman", "Bed-Stuy", 40.6872, -73.9418, None, None, ["bathing"]),
    ("Tatiana Volkova", "Brighton Beach", 40.5776, -73.9614, "ru", None, ["hoyer_lift"]),
    ("Ruth Goldberg", "Riverdale", 40.8900, -73.9120, None, "F", ["companionship"]),
    ("Mohan Lal", "Ozone Park", 40.6794, -73.8507, "hi", None, ["transfers"]),
    ("Eleanor Price", "Bay Ridge", 40.6262, -74.0329, None, None, ["meal_prep"]),
    ("Yusuf Rahman", "Kensington", 40.6395, -73.9721, "ur", None, ["feeding"]),
    ("Grace O'Neil", "Woodside", 40.7454, -73.9030, None, None, ["bathing"]),
    ("Pedro Alvarez", "Sunset Park", 40.6455, -74.0124, "es", None, ["hoyer_lift"]),
    ("Helen Park", "Bayside", 40.7684, -73.7771, "ko", "F", ["dementia"]),
    ("Walter Hughes", "Inwood", 40.8677, -73.9212, None, None, ["mobility", "transfers"]),
    ("Asha Rao-Menon", "Long Island City", 40.7447, -73.9485, None, "F", ["bathing"]),
]

STARTS = [7, 8, 9, 10, 13, 14, 15, 17]  # local start hours


def _phone(i: int) -> str:
    return f"+1555{2000000 + i:07d}"  # 555 numbers are fictional


async def seed(session: AsyncSession, week_start: date, now: datetime | None = None) -> dict:
    """Wipe and recreate all data for the week starting `week_start` (a Monday).

    If `now` is given, visits that already ended are DONE and those running are IN_PROGRESS.
    """
    rng = random.Random(SEED)
    clock_rng = random.Random(SEED + 1)  # separate, so `now` never changes the schedule
    await session.execute(
        text(
            "TRUNCATE agent_events, messages, offers, incidents, client_caregiver_history, visits, "
            "clients, caregivers RESTART IDENTITY CASCADE"
        )
    )

    caregivers: list[Caregiver] = []
    for i, (name, gender, langs, extra) in enumerate(CAREGIVERS):
        base = rng.sample(["bathing", "companionship", "meal_prep", "light_housekeeping"], 1)
        caregivers.append(
            Caregiver(
                name=name,
                phone=_phone(i),
                language=langs,
                skills=sorted(set(extra) | set(base)),
                gender=gender,
                lat=40.70 + rng.uniform(-0.12, 0.18),
                lng=-73.92 + rng.uniform(-0.12, 0.14),
                max_weekly_hours=rng.choice([40, 40, 40, 32, 24]),
                active=(i != 37),  # one inactive caregiver
            )
        )
    session.add_all(caregivers)

    clients: list[Client] = []
    for i, (name, area, lat, lng, lang, gpref, skills) in enumerate(CLIENTS):
        clients.append(
            Client(
                name=name,
                area=area,
                lat=lat,
                lng=lng,
                language_pref=lang,
                gender_pref=gpref,
                required_skills=skills,
                address=f"{100 + i * 7} {area.split()[0]} Ave, Apt {i + 1}",
                notes="Synthetic client.",
            )
        )
    session.add_all(clients)
    await session.flush()

    busy: dict[int, list[tuple[datetime, datetime]]] = defaultdict(list)
    hours: dict[int, float] = defaultdict(float)
    history: dict[tuple[int, int], int] = defaultdict(int)

    def eligible(cg: Caregiver, cl: Client, s: datetime, e: datetime) -> bool:
        return (
            cg.active
            and set(cl.required_skills) <= set(cg.skills)
            and (not cl.gender_pref or cg.gender == cl.gender_pref)
            and not any(overlaps(s, e, a, b) for a, b in busy[cg.id])
            and hours[cg.id] + (e - s).total_seconds() / 3600 <= cg.max_weekly_hours - 4
        )

    def plan_for(ci: int) -> list[tuple[int, int, int]]:
        """(day offset, start hour, duration) for one client's week."""
        if ci == 0:  # Asha Rao: two visits every weekday -> "which one?" ambiguity
            return [(d, h, dur) for d in range(5) for h, dur in ((9, 4), (17, 2))]
        days = sorted(rng.sample(range(7), rng.choice([3, 4, 5])))
        out = []
        for d in days:
            out.append((d, rng.choice(STARTS), rng.choice([2, 3, 4])))
            if rng.random() < 0.15:
                out.append((d, 19, 2))
        return out

    visits: list[Visit] = []
    for ci, cl in enumerate(clients):
        primaries = [
            cg
            for cg in caregivers
            if cg.active
            and set(cl.required_skills) <= set(cg.skills)
            and (not cl.gender_pref or cg.gender == cl.gender_pref)
        ]
        rng.shuffle(primaries)
        for d, h, dur in plan_for(ci):
            day = week_start + timedelta(days=d)
            s = datetime(day.year, day.month, day.day, h, tzinfo=TZ).astimezone(UTC)
            e = s + timedelta(hours=dur)
            cg = next((c for c in primaries if eligible(c, cl, s, e)), None)
            if cg is None:
                continue
            busy[cg.id].append((s, e))
            hours[cg.id] += dur
            history[(cl.id, cg.id)] += 1
            v = Visit(
                client_id=cl.id,
                caregiver_id=cg.id,
                start_at=s,
                end_at=e,
                status=VisitStatus.SCHEDULED,
            )
            if now is not None and s <= now:
                v.clock_in_at = s + timedelta(minutes=clock_rng.randint(-5, 8))
                v.status = VisitStatus.DONE if e <= now else VisitStatus.IN_PROGRESS
            visits.append(v)
    session.add_all(visits)

    # Past relationships beyond this week.
    for (cl_id, cg_id), n in history.items():
        session.add(
            ClientCaregiverHistory(
                client_id=cl_id, caregiver_id=cg_id, visit_count=n + rng.randint(2, 20)
            )
        )
    for _ in range(30):
        cl, cg = rng.choice(clients), rng.choice(caregivers)
        if (cl.id, cg.id) not in history:
            history[(cl.id, cg.id)] = 0
            session.add(
                ClientCaregiverHistory(
                    client_id=cl.id, caregiver_id=cg.id, visit_count=rng.randint(1, 6)
                )
            )
    await session.commit()
    return {"caregivers": len(caregivers), "clients": len(clients), "visits": len(visits)}


def current_monday(now: datetime) -> date:
    local = now.astimezone(TZ).date()
    return local - timedelta(days=local.weekday())


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--week", type=date.fromisoformat, help="Monday of the week to seed")
    ap.add_argument("--database-url", default=get_settings().database_url)
    args = ap.parse_args()
    now = datetime.now(UTC)
    engine = create_async_engine(args.database_url)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        if args.week:
            counts = await seed(session, args.week)
        else:
            counts = await seed(session, current_monday(now), now=now)
    await engine.dispose()
    print(f"Seeded {counts}")


if __name__ == "__main__":
    asyncio.run(main())
