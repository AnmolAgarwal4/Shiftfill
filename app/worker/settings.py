"""arq worker settings: `arq app.worker.settings.WorkerSettings`."""

from __future__ import annotations

from typing import Any, ClassVar

from arq import cron
from arq.connections import RedisSettings

from app.config import get_settings
from app.worker import jobs


class WorkerSettings:
    functions: ClassVar[list[Any]] = [
        jobs.noop,
        jobs.send_offers,
        jobs.expire_offer,
        jobs.process_inbound,
    ]
    cron_jobs: ClassVar[list[Any]] = [
        # Every minute. unique=True: arq won't start a second copy while one runs.
        cron(jobs.clock_in_monitor, minute=None, second=0, unique=True, run_at_startup=False),
    ]
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_tries = 3
    job_timeout = 300
