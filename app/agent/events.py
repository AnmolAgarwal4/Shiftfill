"""Agent event sinks: every LLM call and agent step ends up in agent_events (the UI timeline)."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.llm_client import EventSink
from app.models import AgentEvent


def db_sink(session: AsyncSession, incident_id: int | None) -> EventSink:
    async def sink(event: dict[str, Any]) -> None:
        session.add(AgentEvent(incident_id=incident_id, **event))
        await session.flush()

    return sink


class MemorySink:
    """Collects events in memory (evals, tests)."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def __call__(self, event: dict[str, Any]) -> None:
        self.events.append(event)

    @property
    def llm_events(self) -> list[dict[str, Any]]:
        return [e for e in self.events if e.get("model")]

    def tokens(self) -> int:
        return sum(e.get("tokens_in", 0) + e.get("tokens_out", 0) for e in self.events)

    def latency_ms(self) -> int:
        return sum(e.get("latency_ms", 0) for e in self.events)
