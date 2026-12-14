"""Thin job-queue interface so app code doesn't depend on arq directly (and tests can record)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Protocol


class JobQueue(Protocol):
    async def enqueue(
        self, name: str, *args: Any, defer_by: timedelta | None = None, job_id: str | None = None
    ) -> None: ...


class ArqQueue:
    def __init__(self, redis_url: str) -> None:
        self.redis_url = redis_url
        self._pool: Any = None

    async def _get(self) -> Any:
        if self._pool is None:
            from arq import create_pool
            from arq.connections import RedisSettings

            self._pool = await create_pool(RedisSettings.from_dsn(self.redis_url))
        return self._pool

    async def enqueue(
        self, name: str, *args: Any, defer_by: timedelta | None = None, job_id: str | None = None
    ) -> None:
        pool = await self._get()
        await pool.enqueue_job(name, *args, _defer_by=defer_by, _job_id=job_id)


class RecordingQueue:
    """Tests: records jobs instead of running them."""

    def __init__(self) -> None:
        self.jobs: list[tuple[str, tuple[Any, ...], timedelta | None, str | None]] = []

    async def enqueue(
        self, name: str, *args: Any, defer_by: timedelta | None = None, job_id: str | None = None
    ) -> None:
        self.jobs.append((name, args, defer_by, job_id))

    def pop(self, name: str) -> list[tuple[Any, ...]]:
        found = [j[1] for j in self.jobs if j[0] == name]
        self.jobs = [j for j in self.jobs if j[0] != name]
        return found
