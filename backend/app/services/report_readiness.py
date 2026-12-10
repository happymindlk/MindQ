"""Report readiness for HR dashboards: ``generating`` | ``ready`` | ``failed``.

The report page derives ``report_status`` from the live synthesis cache
(``MindQReportResponse.report_status``). Dashboards list many candidates, so
they use a cheap batched approximation instead of recomputing synthesis cache
keys per row:

* ``ready``: the stored AI synthesis (``candidate_evaluations``) is readable and
  newer than the candidate's last finalized module (or the package has no role
  brief, so no synthesis is due).
* ``failed``: synthesis failed, the per-candidate cap is spent, or nothing has
  landed within ``REPORT_STALL_AFTER`` of the work becoming due (lost job,
  dead worker). HR gets a Retry action instead of an endless spinner.
* ``generating``: otherwise.

A Retry restarts the stall clock via a short-lived marker (ARQ Redis when
available, else process memory).
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobs.settings import get_arq_pool
from app.models.candidate_evaluation import CandidateEvaluation
from app.models.candidate_progress import CandidateProgress
from app.schemas.mindq_report import ReportStatus
from app.services.candidate_service import COMPLETED_STATUS
from app.services.jd_scoring import resolve_job_description, synthesis_cap_reached

logger = logging.getLogger(__name__)

# No synthesis this long after it became due → surface ``failed`` + Retry.
REPORT_STALL_AFTER = timedelta(minutes=10)
# Retry markers outlive one stall window so a retried row shows generating.
REPORT_RETRY_MARK_TTL_SECONDS = int(REPORT_STALL_AFTER.total_seconds()) + 60

_READY_EVAL_STATUSES = frozenset({"ok", "held_for_review"})
_local_retry_marks: dict[UUID, float] = {}


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def dashboard_report_status(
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
) -> ReportStatus | None:
    """Pure readiness rule for one dashboard row.

    Args:
        report_available: Output of ``report_eligible`` for the candidate.
        has_job_description: Whether the package yields a role brief.
        eval_status: ``candidate_evaluations.status`` or None when missing.
        eval_generated_at: When that evaluation row was written.
        last_completed_at: Latest finalized module for the candidate.
        synthesis_capped: Per-candidate Gemini budget spent.
        retry_requested_at: Last HR Retry, if still remembered.
        close_time: Package deadline (Incomplete reports become due then).
        now: Clock override.

    Returns:
        ``None`` while no report is available, else the readiness status.
    """
    if not report_available:
        return None
    if not has_job_description:
        return "ready"
    current = _aware(now) or datetime.now(timezone.utc)
    last = _aware(last_completed_at)
    generated = _aware(eval_generated_at)
    retry = _aware(retry_requested_at)
    fresh = generated is not None and (last is None or generated >= last)
    if fresh and eval_status in _READY_EVAL_STATUSES:
        return "ready"
    retried_since = retry is not None and (generated is None or retry > generated)
    if fresh and eval_status == "failed" and not retried_since:
        return "failed"
    if synthesis_capped:
        return "failed"
    close = _aware(close_time)
    due_marks = [t for t in (last, retry) if t is not None]
    if close is not None and close <= current:
        due_marks.append(close)
    if due_marks and current - max(due_marks) > REPORT_STALL_AFTER:
        return "failed"
    return "generating"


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
    """Drop in-process retry markers (tests)."""
    _local_retry_marks.clear()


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

    for r in eligible:
        cid = r.candidate.id
        eval_status, generated_at = evals.get(cid, (None, None))
        out[cid] = dashboard_report_status(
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
    """Queue a fresh synthesis run for a failed or stalled report.

    Idempotent: inside the refresh cooldown (or while a job runs) nothing new
    is queued, so double clicks and many HR tabs never start a Gemini storm.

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
            "Report generation failed. Please contact support.",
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
    # Lazy: app.jobs.enqueue imports services that import this module.
    from app.jobs.enqueue import enqueue_refresh_report_synthesis
    from app.services.background import claim_report_refresh

    await mark_report_retry(candidate.id)
    if claim_report_refresh(candidate.id):
        await enqueue_refresh_report_synthesis(candidate.id)
        logger.info("report_retry_queued candidate_id=%s", candidate.id)
    else:
        logger.info("report_retry_deduped candidate_id=%s", candidate.id)
    return "generating"
