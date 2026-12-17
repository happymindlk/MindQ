"""Report readiness for HR dashboards: ``generating`` | ``ready`` | ``failed``.

The report page derives ``report_status`` from the live synthesis cache
(``MindQReportResponse.report_status``). Dashboards list many candidates, so
they use a cheap batched approximation instead of recomputing synthesis cache
keys per row:

* ``ready``: the stored synthesis (``candidate_evaluations``) is readable and
  newer than the candidate's last finalized module (or the package has no role
  brief, so no synthesis is due).
* ``failed``: only once the per-candidate synthesis budget is spent (the
  bounded automatic retries are exhausted). The quantitative report still
  opens; only the narrative sections stay empty.
* ``generating``: otherwise.

Self-healing: a failed run, or nothing landing within ``REPORT_STALL_AFTER`` of
the work becoming due (lost job, dead worker), is never surfaced as a terminal
state that needs a person to press Retry. The dashboard and the report view
re-queue synthesis themselves (``heal_report_synthesis``), guarded by a short
in-flight lock (``synthesis_lock_ttl_seconds()``) so concurrent viewers, polls and
API processes never queue duplicate runs. Each re-queue restarts the stall
clock via a short-lived marker (ARQ Redis when available, else process memory).
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Iterable, Mapping
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobs.settings import get_arq_pool
from app.models.candidate_evaluation import CandidateEvaluation
from app.models.candidate_progress import CandidateProgress
from app.schemas.mindq_report import ReportStatus
from app.services.candidate_service import COMPLETED_STATUS
from app.services.jd_scoring import (
    resolve_job_description,
    synthesis_cap_reached,
    synthesis_run_lock_ttl_seconds,
)

logger = logging.getLogger(__name__)

# No synthesis this long after it became due → re-queue it automatically.
REPORT_STALL_AFTER = timedelta(minutes=10)
# Retry markers outlive one stall window so a re-queued row shows generating.
REPORT_RETRY_MARK_TTL_SECONDS = int(REPORT_STALL_AFTER.total_seconds()) + 60

_READY_EVAL_STATUSES = frozenset({"ok", "held_for_review"})
_local_retry_marks: dict[UUID, float] = {}
_local_synthesis_locks: dict[UUID, float] = {}


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def dashboard_report_state(
    *,
    report_available: bool,
    has_job_description: bool,
    eval_status: str | None,
    eval_generated_at: datetime | None,
    last_completed_at: datetime | None,
    synthesis_capped: bool,
    retry_requested_at: datetime | None = None,
    close_time: datetime | None = None,
    now: datetime | None = None,
) -> tuple[ReportStatus | None, bool]:
    """Pure readiness rule for one dashboard row, plus whether it needs healing.

    Args:
        report_available: Output of ``report_eligible`` for the candidate.
        has_job_description: Whether the package yields a role brief.
        eval_status: ``candidate_evaluations.status`` or None when missing.
        eval_generated_at: When that evaluation row was written.
        last_completed_at: Latest finalized module for the candidate.
        synthesis_capped: Per-candidate synthesis budget spent.
        retry_requested_at: Last automatic or manual re-queue, if remembered.
        close_time: Package deadline (Incomplete reports become due then).
        now: Clock override.

    Returns:
        ``(status, needs_heal)``. ``status`` is ``None`` while no report is
        available and ``failed`` only once the synthesis budget is spent.
        ``needs_heal`` is True when the last run failed or stalled, so
        synthesis should be re-queued automatically.
    """
    if not report_available:
        return None, False
    if not has_job_description:
        return "ready", False
    current = _aware(now) or datetime.now(timezone.utc)
    last = _aware(last_completed_at)
    generated = _aware(eval_generated_at)
    retry = _aware(retry_requested_at)
    fresh = generated is not None and (last is None or generated >= last)
    if fresh and eval_status in _READY_EVAL_STATUSES:
        return "ready", False
    if synthesis_capped:
        return "failed", False
    retried_since = retry is not None and (generated is None or retry > generated)
    if fresh and eval_status == "failed" and not retried_since:
        return "generating", True
    close = _aware(close_time)
    due_marks = [t for t in (last, retry) if t is not None]
    if close is not None and close <= current:
        due_marks.append(close)
    stalled = bool(due_marks) and current - max(due_marks) > REPORT_STALL_AFTER
    return "generating", stalled


def dashboard_report_status(**kwargs: Any) -> ReportStatus | None:
    """``report_status`` half of ``dashboard_report_state`` (same arguments)."""
    return dashboard_report_state(**kwargs)[0]


# --- retry markers -------------------------------------------------------------


def _retry_key(candidate_id: UUID) -> str:
    return f"mindq:report_retry:{candidate_id}"


async def mark_report_retry(candidate_id: UUID, *, now: float | None = None) -> None:
    """Remember that HR asked to regenerate this report (restarts the stall clock)."""
    stamp = time.time() if now is None else now
    pool = get_arq_pool()
    if pool is not None:
        try:
            await pool.set(_retry_key(candidate_id), str(stamp), ex=REPORT_RETRY_MARK_TTL_SECONDS)
            return
        except Exception:  # noqa: BLE001 - fall back to process memory
            logger.warning("report_retry_mark_redis_failed candidate_id=%s", candidate_id)
    _local_retry_marks[candidate_id] = stamp


async def load_report_retry_marks(
    candidate_ids: Iterable[UUID], *, now: float | None = None
) -> dict[UUID, datetime]:
    """Retry timestamps still inside their TTL, keyed by candidate id."""
    ids = list(dict.fromkeys(candidate_ids))
    if not ids:
        return {}
    current = time.time() if now is None else now
    raw: dict[UUID, float] = {}
    pool = get_arq_pool()
    if pool is not None:
        try:
            values = await pool.mget(*[_retry_key(cid) for cid in ids])
            for cid, value in zip(ids, values):
                if value is not None:
                    raw[cid] = float(value.decode() if isinstance(value, bytes) else value)
        except Exception:  # noqa: BLE001 - readiness must still render
            logger.warning("report_retry_marks_redis_failed count=%s", len(ids))
    for cid in ids:
        stamp = _local_retry_marks.get(cid)
        if stamp is None:
            continue
        if current - stamp > REPORT_RETRY_MARK_TTL_SECONDS:
            _local_retry_marks.pop(cid, None)
            continue
        raw[cid] = max(stamp, raw.get(cid, stamp))
    return {cid: datetime.fromtimestamp(ts, tz=timezone.utc) for cid, ts in raw.items()}


def reset_report_retry_marks() -> None:
    """Drop in-process retry markers and synthesis locks (tests)."""
    _local_retry_marks.clear()
    _local_synthesis_locks.clear()


# --- self-healing ----------------------------------------------------------------


def synthesis_lock_ttl_seconds() -> int:
    """In-flight lock TTL: one automatic re-queue per candidate per window.

    Shared by every API process through Redis. Matches the synthesis run lock
    (deadline + grace), so a re-queue cannot fire while a run is still inside
    its deadline. The lifetime synthesis cap
    (``MAX_CANDIDATE_SYNTHESIS_ATTEMPTS``) bounds how many runs this can start.
    """
    return synthesis_run_lock_ttl_seconds()


def _synthesis_lock_key(candidate_id: UUID) -> str:
    return f"mindq:report_synthesis_lock:{candidate_id}"


async def claim_synthesis_lock(candidate_id: UUID, *, now: float | None = None) -> bool:
    """Take the short in-flight lock that gates an automatic synthesis re-queue.

    Redis ``SET NX EX`` when the ARQ pool is up (shared by every API process),
    else a process-memory lock with the same TTL.

    Args:
        candidate_id: Candidate whose synthesis would be re-queued.
        now: Monotonic clock override for the in-memory fallback (tests).

    Returns:
        True when the caller owns the lock and should queue synthesis; False
        while a run is in flight in this process or another caller queued one
        within ``synthesis_lock_ttl_seconds()``.
    """
    # Lazy: app.services.background imports modules that import this one.
    from app.services.background import is_ai_job_inflight

    if is_ai_job_inflight(candidate_id):
        return False
    ttl = synthesis_lock_ttl_seconds()
    pool = get_arq_pool()
    if pool is not None:
        try:
            acquired = await pool.set(
                _synthesis_lock_key(candidate_id),
                "1",
                ex=ttl,
                nx=True,
            )
            return bool(acquired)
        except Exception:  # noqa: BLE001 - fall back to process memory
            logger.warning("report_synthesis_lock_redis_failed candidate_id=%s", candidate_id)
    current = time.monotonic() if now is None else now
    for key, taken_at in list(_local_synthesis_locks.items()):
        if current - taken_at >= ttl:
            _local_synthesis_locks.pop(key, None)
    if candidate_id in _local_synthesis_locks:
        return False
    _local_synthesis_locks[candidate_id] = current
    return True


async def heal_report_synthesis(
    candidate_id: UUID,
    enqueue: Callable[[UUID], Awaitable[Any]] | None = None,
) -> bool:
    """Re-queue narrative synthesis unless a run was queued moments ago.

    Never raises: a dashboard or report view must still render when Redis or
    the queue is unavailable.

    Args:
        candidate_id: Candidate whose narrative is missing, failed or stalled.
        enqueue: Queue function; defaults to ``enqueue_refresh_report_synthesis``
            without waiting on the run.

    Returns:
        True when this call queued a run.
    """
    try:
        if not await claim_synthesis_lock(candidate_id):
            return False
        if enqueue is None:
            # Lazy: app.jobs.enqueue imports services that import this module.
            from app.jobs.enqueue import enqueue_refresh_report_synthesis

            await enqueue_refresh_report_synthesis(candidate_id, await_inline=False)
        else:
            await enqueue(candidate_id)
        # Restarts the dashboard stall clock so the row reads ``generating``.
        await mark_report_retry(candidate_id)
    except Exception:  # noqa: BLE001 - healing is best-effort
        logger.warning(
            "report_synthesis_heal_failed candidate_id=%s", candidate_id, exc_info=True
        )
        return False
    logger.info("report_synthesis_heal_queued candidate_id=%s", candidate_id)
    return True


# --- batched dashboard loader ----------------------------------------------------


def _has_job_description(package: Any) -> bool:
    """Whether synthesis is due at all (same rule as ``resolve_job_description``)."""
    if package is None:
        return False
    try:
        return bool(resolve_job_description(package))
    except AttributeError:
        # Partial row (e.g. a projection without ``description``).
        role = getattr(package, "target_role", None) or getattr(package, "title", None) or ""
        return bool((getattr(package, "description", None) or "").strip() or role.strip())


@dataclass(frozen=True)
class ReadinessInput:
    """One dashboard row awaiting a readiness verdict."""

    candidate: Any
    package: Any
    report_available: bool


async def load_dashboard_report_statuses(
    session: AsyncSession,
    rows: Iterable[ReadinessInput],
    *,
    last_completed: Mapping[UUID, datetime | None] | None = None,
    now: datetime | None = None,
) -> dict[UUID, ReportStatus | None]:
    """Readiness for many dashboard rows in one or two queries (no N+1).

    Args:
        session: Async database session.
        rows: Candidates with their package and report eligibility.
        last_completed: Already-loaded latest finalized module per candidate
            (skips the progress query when given).
        now: Clock override.

    Returns:
        Candidate id → ``report_status`` (None when no report is available).
    """
    items = list(rows)
    out: dict[UUID, ReportStatus | None] = {r.candidate.id: None for r in items}
    eligible = [r for r in items if r.report_available]
    if not eligible:
        return out
    ids = [r.candidate.id for r in eligible]

    evals = {
        row[0]: (row[1], row[2])
        for row in (
            await session.execute(
                select(
                    CandidateEvaluation.candidate_id,
                    CandidateEvaluation.status,
                    CandidateEvaluation.generated_at,
                ).where(CandidateEvaluation.candidate_id.in_(ids))
            )
        ).all()
    }
    if last_completed is not None:
        last_done = dict(last_completed)
    else:
        last_done = {
            row[0]: row[1]
            for row in (
                await session.execute(
                    select(
                        CandidateProgress.candidate_id, func.max(CandidateProgress.completed_at)
                    )
                    .where(
                        CandidateProgress.candidate_id.in_(ids),
                        CandidateProgress.status == COMPLETED_STATUS,
                    )
                    .group_by(CandidateProgress.candidate_id)
                )
            ).all()
        }
    retries = await load_report_retry_marks(ids)

    heal: list[UUID] = []
    for r in eligible:
        cid = r.candidate.id
        eval_status, generated_at = evals.get(cid, (None, None))
        out[cid], needs_heal = dashboard_report_state(
            report_available=True,
            has_job_description=_has_job_description(r.package),
            eval_status=eval_status,
            eval_generated_at=generated_at,
            last_completed_at=last_done.get(cid),
            synthesis_capped=synthesis_cap_reached(
                getattr(r.candidate, "synthesis_attempt_count", 0)
            ),
            retry_requested_at=retries.get(cid),
            close_time=getattr(r.package, "close_time", None),
            now=now,
        )
        if needs_heal:
            heal.append(cid)
    # Failed or stalled runs recover on their own: no Retry button and no
    # terminal state. The in-flight lock and the lifetime cap bound re-queues.
    for cid in heal:
        await heal_report_synthesis(cid)
    return out


# --- retry ---------------------------------------------------------------------------


class ReportRetryError(Exception):
    """A retry cannot be accepted; ``code`` / ``status_code`` map to HTTP."""

    def __init__(self, code: str, message: str, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


async def request_report_retry(session: AsyncSession, candidate: Any) -> ReportStatus:
    """Queue a fresh synthesis run for a failed or stalled report (ops / API).

    Reports heal on their own (``heal_report_synthesis``); no UI calls this
    any more. Idempotent: inside the in-flight lock (or while a job runs)
    nothing new is queued.

    Args:
        session: Async database session.
        candidate: Candidate row (tenant access already verified).

    Returns:
        ``generating``.

    Raises:
        ReportRetryError: ``SYNTHESIS_CAP`` when the budget is spent, or
            ``REPORT_NOT_AVAILABLE`` when no module is finalized yet.
    """
    if synthesis_cap_reached(getattr(candidate, "synthesis_attempt_count", 0)):
        raise ReportRetryError(
            "SYNTHESIS_CAP",
            "Automatic report generation attempts are used up for this candidate.",
        )
    finalized = (
        await session.execute(
            select(func.count(CandidateProgress.id)).where(
                CandidateProgress.candidate_id == candidate.id,
                CandidateProgress.status == COMPLETED_STATUS,
            )
        )
    ).scalar_one()
    if not finalized:
        raise ReportRetryError(
            "REPORT_NOT_AVAILABLE", "The report is not available yet."
        )
    if await heal_report_synthesis(candidate.id):
        logger.info("report_retry_queued candidate_id=%s", candidate.id)
    else:
        logger.info("report_retry_deduped candidate_id=%s", candidate.id)
    return "generating"
