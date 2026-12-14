"""arq job functions. Each opens its own session and delegates to the orchestrator.

Every job re-checks database state before acting (see orchestrator), so running a
job twice is harmless.
"""

from __future__ import annotations

from typing import Any

from app.agent import orchestrator as wf
from app.db import SessionLocal
from app.deps import get_deps


async def noop(ctx: dict[str, Any]) -> str:
    return "ok"


async def send_offers(ctx: dict[str, Any], incident_id: int, offer_ids: list[int]) -> None:
    async with SessionLocal() as session:
        await wf.send_offers(session, ctx.get("deps") or get_deps(), incident_id, offer_ids)


async def expire_offer(ctx: dict[str, Any], offer_id: int) -> None:
    async with SessionLocal() as session:
        await wf.expire_offer(session, ctx.get("deps") or get_deps(), offer_id)


async def process_inbound(ctx: dict[str, Any], message_id: int) -> dict[str, Any]:
    async with SessionLocal() as session:
        return await wf.process_inbound(session, ctx.get("deps") or get_deps(), message_id)


async def clock_in_monitor(ctx: dict[str, Any]) -> list[int]:
    async with SessionLocal() as session:
        return await wf.clock_in_monitor(session, ctx.get("deps") or get_deps())
