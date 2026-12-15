"""ARQ worker process entrypoint: ``arq app.jobs.worker.WorkerSettings``."""
from __future__ import annotations

import logging
from typing import Any

from arq import cron
from sqlalchemy import text

from app.config import settings
from app.database import engine
from app.jobs.settings import adopt_arq_pool, redis_settings_from_url
from app.jobs.tasks import (
    TASK_FUNCTIONS,
    task_reconcile_unscored,
    task_sweep_closed_packages,
    task_sweep_expired_assessments,
    task_sweep_stale_sessions,
)
from app.observability import configure_logging
from app.sentry_init import init_sentry
from app.services.gemini_client import shutdown_gemini_executor

configure_logging(debug=settings.DEBUG)
# Sentry was defined but never initialized; no-op unless SENTRY_DSN is set.
init_sentry(settings)
logger = logging.getLogger(__name__)


async def on_startup(ctx: dict[str, Any]) -> None:
    """Warm the worker's DB pool before jobs start.

    Args:
        ctx: ARQ worker context dict (mutable).
    """
    try:
        async with engine.begin() as conn:
            await conn.execute(text("SELECT 1"))
        logger.info("arq_worker_db_warmed", extra={"event": "arq_worker_db_warmed"})
    except Exception:
        logger.warning(
            "arq_worker_db_warmup_failed",
            exc_info=True,
            extra={"event": "arq_worker_db_warmup_failed"},
        )
    # Share ARQ's Redis connection with enqueue helpers and Redis locks
    # (synthesis run lock, follow-up refreshes) running inside jobs.
    adopt_arq_pool(ctx.get("redis"))
    ctx["worker_started"] = True


async def on_shutdown(ctx: dict[str, Any]) -> None:
    """Dispose the SQLAlchemy engine when the worker exits.

    Args:
        ctx: ARQ worker context dict.
    """
    del ctx
    adopt_arq_pool(None)
    shutdown_gemini_executor()
    await engine.dispose()
    logger.info("arq_worker_stopped", extra={"event": "arq_worker_stopped"})


class WorkerSettings:
    """ARQ worker configuration consumed by the ``arq`` CLI."""

    functions = list(TASK_FUNCTIONS)
    # Safety net every minute; exact-time finalize is deferred at module start.
    cron_jobs = [
        cron(task_sweep_expired_assessments, second={0, 30}, run_at_startup=True),
        # Deadline passed: evaluate Incomplete (>= 1 finished) candidates now.
        cron(task_sweep_closed_packages, second=10, run_at_startup=True),
        # Re-queue COMPLETED-but-unscored attempts every 5 minutes.
        cron(
            task_reconcile_unscored,
            minute=set(range(0, 60, 5)),
            second=15,
            run_at_startup=True,
        ),
        # Close portal sessions past TTL (EXPIRED) or idle 90 min (ABANDONED).
        cron(
            task_sweep_stale_sessions,
            minute=set(range(0, 60, 5)),
            second=45,
            run_at_startup=True,
        ),
    ]
    redis_settings = redis_settings_from_url()
    max_jobs = settings.ARQ_MAX_JOBS
    job_timeout = settings.ARQ_JOB_TIMEOUT
    max_tries = settings.ARQ_MAX_TRIES
    # Allow the same deterministic job_id to be reused soon after success
    # (e.g. a later report refresh once scores change).
    keep_result = 60
    on_startup = on_startup
    on_shutdown = on_shutdown
