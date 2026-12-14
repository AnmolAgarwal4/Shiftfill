"""Database-backed tools for the call-off parser. Plain code: fuzzy names, time windows."""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta
from difflib import SequenceMatcher
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agent.parser import FindVisitsArgs
from app.models import Caregiver, Visit, VisitStatus

HONORIFICS = {
    "mr",
    "mrs",
    "ms",
    "miss",
    "mx",
    "dr",
    "aunty",
    "auntie",
    "uncle",
    "ji",
    "sir",
    "maam",
}
SEARCHABLE = (VisitStatus.SCHEDULED, VisitStatus.FILLED)
MAX_ROWS = 10
# Loose on purpose: an extra match becomes an ambiguity (human decides); a missed
# match on a typo ("Rau" for "Rao") would silently find nothing.
NAME_MATCH = 0.65
TIME_WINDOW = timedelta(minutes=90)


def _tokens(name: str) -> list[str]:
    words = re.findall(r"[a-z]+", name.lower())
    return [w for w in words if w not in HONORIFICS]


def name_score(query: str, full_name: str) -> float:
    """Best fuzzy match of every query token against the name's tokens (typo tolerant)."""
    q, n = _tokens(query), _tokens(full_name)
    if not q or not n:
        return 0.0
    per_token = [max(SequenceMatcher(None, a, b).ratio() for b in n) for a in q]
    return sum(per_token) / len(per_token)


def parse_time_hint(hint: str) -> tuple[time, time] | None:
    """'9am' / '9:30' / '14:00' / 'morning' -> a local time window, else None."""
    h = hint.strip().lower()
    words = {
        "morning": (time(5), time(12)),
        "subah": (time(5), time(12)),
        "afternoon": (time(12), time(17)),
        "dopahar": (time(12), time(17)),
        "evening": (time(17), time(23, 59)),
        "shaam": (time(17), time(23, 59)),
        "night": (time(19), time(23, 59)),
        "raat": (time(19), time(23, 59)),
    }
    for w, window in words.items():
        if w in h:
            return window
    m = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?", h)
    if not m:
        return None
    hour, minute = int(m.group(1)), int(m.group(2) or 0)
    ampm = (m.group(3) or "").replace(".", "")
    if ampm == "pm" and hour < 12:
        hour += 12
    if ampm == "am" and hour == 12:
        hour = 0
    if not ampm and 1 <= hour <= 6:
        hour += 12  # "can't do 3" at a home-care agency means 3pm
    if hour > 23 or minute > 59:
        return None
    center = datetime(2000, 1, 1, hour, minute)
    return ((center - TIME_WINDOW).time(), (center + TIME_WINDOW).time())


class DbParserTools:
    def __init__(self, session: AsyncSession, now: datetime, tz: str) -> None:
        self.session = session
        self.now = now
        self.tz = ZoneInfo(tz)

    async def find_visits(self, args: FindVisitsArgs) -> list[dict[str, Any]]:
        if args.date:
            day = datetime.strptime(args.date, "%Y-%m-%d").replace(tzinfo=self.tz)
            lo, hi = day, day + timedelta(days=1)
        else:
            today = self.now.astimezone(self.tz).replace(hour=0, minute=0, second=0, microsecond=0)
            lo, hi = today, today + timedelta(days=3)

        rows = (
            await self.session.scalars(
                select(Visit)
                .options(selectinload(Visit.client), selectinload(Visit.caregiver))
                .where(Visit.start_at >= lo, Visit.start_at < hi, Visit.status.in_(SEARCHABLE))
                .order_by(Visit.start_at, Visit.id)
            )
        ).all()

        window = parse_time_hint(args.time_hint) if args.time_hint else None
        scored: list[tuple[float, Visit]] = []
        for v in rows:
            score = 1.0
            if args.client_name:
                s = name_score(args.client_name, v.client.name)
                if s < NAME_MATCH:
                    continue
                score *= s
            if args.caregiver_name:
                if v.caregiver is None:
                    continue
                s = name_score(args.caregiver_name, v.caregiver.name)
                if s < NAME_MATCH:
                    continue
                score *= s
            if window:
                t = v.start_at.astimezone(self.tz).time()
                lo_t, hi_t = window
                if not (lo_t <= t <= hi_t):
                    continue
            scored.append((score, v))

        scored.sort(key=lambda x: (-x[0], x[1].start_at))
        return [self._row(v) for _, v in scored[:MAX_ROWS]]

    def _row(self, v: Visit) -> dict[str, Any]:
        s, e = v.start_at.astimezone(self.tz), v.end_at.astimezone(self.tz)
        return {
            "visit_id": v.id,
            "client_name": v.client.name,
            "caregiver_id": v.caregiver_id,
            "caregiver_name": v.caregiver.name if v.caregiver else None,
            "start": s.strftime("%a %Y-%m-%d %H:%M"),
            "end": e.strftime("%H:%M"),
            "status": str(v.status),
        }

    async def get_caregiver_by_phone(self, phone: str) -> dict[str, Any] | None:
        cg = await self.session.scalar(select(Caregiver).where(Caregiver.phone == phone))
        return {"id": cg.id, "name": cg.name} if cg else None
