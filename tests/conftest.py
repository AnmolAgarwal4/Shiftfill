"""Test fixtures. Tests run against a real Postgres (shiftfill_test) and never a real LLM."""

from __future__ import annotations

import os

os.environ.setdefault(
    "TEST_DATABASE_URL", "postgresql+asyncpg://shiftfill:shiftfill@localhost:5432/shiftfill_test"
)
os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
os.environ["LLM_PROVIDER"] = "fake"
os.environ["SMS_MODE"] = "MOCK"
os.environ["AGENCY_TIMEZONE"] = "America/New_York"

from collections.abc import AsyncIterator  # noqa: E402
from datetime import UTC, datetime, timedelta  # noqa: E402

import pytest  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.models import Base, Caregiver, Client, Visit, VisitStatus  # noqa: E402

TABLES = [
    "agent_events",
    "messages",
    "offers",
    "incidents",
    "client_caregiver_history",
    "visits",
    "clients",
    "caregivers",
]


@pytest.fixture(scope="session")
async def engine() -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(os.environ["TEST_DATABASE_URL"], pool_size=10)
    async with eng.begin() as conn:
        # Schema comes from the Alembic migration so tests exercise the real constraints.
        exists = await conn.scalar(text("SELECT to_regclass('public.visits') IS NOT NULL"))
    if not exists:
        # Build the schema from the real Alembic migration (not create_all), so tests
        # exercise the exact constraints production has. Alembic's env.py calls
        # asyncio.run(), so it has to run in a separate thread.
        import asyncio

        from alembic import command
        from alembic.config import Config

        os.environ["ALEMBIC_DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
        await asyncio.to_thread(command.upgrade, Config("alembic.ini"), "head")
    assert Base.metadata.tables  # models imported
    yield eng
    await eng.dispose()


@pytest.fixture
async def session_factory(engine: AsyncEngine) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY CASCADE"))
    yield async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def session(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with session_factory() as s:
        yield s


# A fixed Monday 08:00 America/New_York (13:00 UTC) used across tests.
T0 = datetime(2026, 1, 5, 13, 0, tzinfo=UTC)


def at(hours: float) -> datetime:
    return T0 + timedelta(hours=hours)


async def make_caregiver(session: AsyncSession, **kw: object) -> Caregiver:
    n = (
        kw.pop("n", None)
        or (await session.execute(text("SELECT count(*) FROM caregivers"))).scalar()
    )
    defaults: dict[str, object] = dict(
        name=f"Caregiver {n}",
        phone=f"+1555000{int(n) + 1:04d}",  # type: ignore[arg-type]
        language=["en"],
        skills=["bathing"],
        gender="F",
        lat=40.75,
        lng=-73.99,
        max_weekly_hours=40.0,
        active=True,
    )
    defaults.update(kw)
    cg = Caregiver(**defaults)
    session.add(cg)
    await session.flush()
    return cg


async def make_client(session: AsyncSession, **kw: object) -> Client:
    defaults: dict[str, object] = dict(
        name="Asha Rao",
        address="12 Elm St, Queens, NY",
        area="Astoria",
        lat=40.76,
        lng=-73.92,
        language_pref=None,
        gender_pref=None,
        required_skills=[],
        notes="",
    )
    defaults.update(kw)
    c = Client(**defaults)
    session.add(c)
    await session.flush()
    return c


async def make_visit(
    session: AsyncSession,
    client: Client,
    start: datetime,
    hours: float = 2,
    caregiver: Caregiver | None = None,
    status: VisitStatus | None = None,
) -> Visit:
    v = Visit(
        client_id=client.id,
        caregiver_id=caregiver.id if caregiver else None,
        start_at=start,
        end_at=start + timedelta(hours=hours),
        status=status or (VisitStatus.SCHEDULED if caregiver else VisitStatus.OPEN),
    )
    session.add(v)
    await session.flush()
    return v
