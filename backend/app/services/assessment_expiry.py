"""Server-side finalizer for timed assessments past their deadline.

When a candidate starts a timed module and then closes the browser, the
attempt stays ``IN_PROGRESS`` until something submits it. This module
sweeps those rows, runs the same ``submit_test`` → scoring queue path as a
normal submit (using already-persisted ``candidate_responses``), and is
safe to call from every web worker via row locks + status transitions.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.database import SessionLocal
from app.exceptions import AssessmentAlreadySubmittedError
from app.jobs.enqueue import enqueue_finalize_and_score_ai, enqueue_refresh_report_synthesis
from app.models.assessment import Assessment
from app.models.candidate import Candidate
from app.models.candidate_progress import CandidateProgress
from app.models.candidate_response import CandidateResponse
from app.models.package import Package
from app.services.candidate_service import (
    COMPLETED_STATUS,
    IN_PROGRESS_STATUS,
    CandidateService,
    is_display_expired,
    request_clock,
)
from app.services.candidate_sessions import session_for_event, session_telemetry
from app.services.package_completion import all_questions_answered
from app.services.session_log import MODULE_TIMEOUT, duration_from_progress, record_session_event

logger = logging.getLogger("app.assessment_expiry")

# Periodic sweep interval for the dev-only in-process loop (ARQ cron runs at :00/:30).
EXPIRY_SWEEP_INTERVAL_SECONDS = 45
# Rows finalized per sweep; the next cron tick picks up any remainder.
EXPIRY_SWEEP_BATCH_LIMIT = 100


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def _answer_counts(
    session: AsyncSession, candidate_id: UUID, assessment_id: UUID
) -> tuple[int, int] | None:
    """``(answered, total)`` for one attempt, or None when it cannot be read.

    Best effort: auto-submit metadata must never block finalization.
    """
    try:
        answered_sq = (
            select(func.count(CandidateResponse.id))
            .where(
                CandidateResponse.candidate_id == candidate_id,
                CandidateResponse.assessment_id == assessment_id,
                func.jsonb_typeof(CandidateResponse.response) != "null",
            )
            .scalar_subquery()
        )
        row = (
            await session.execute(
                select(
                    func.coalesce(func.jsonb_array_length(Assessment.questions), 0),
                    answered_sq,
                ).where(Assessment.id == assessment_id)
            )
        ).one_or_none()
    except Exception:  # noqa: BLE001 - metadata only
        logger.debug("auto_submit_counts_unavailable assessment_id=%s", assessment_id, exc_info=True)
        return None
    if row is None:
        return None
    try:
        return int(row[1] or 0), int(row[0] or 0)
    except (TypeError, ValueError, IndexError):
        return None


async def list_expired_in_progress(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    candidate_id: UUID | None = None,
) -> list[tuple[CandidateProgress, Assessment]]:
    """Return ``IN_PROGRESS`` attempts whose display deadline has passed.

    Args:
        session: Async database session.
        now: Clock override for tests; defaults to the database ``now()`` so
            app-node clock skew cannot move the deadline (P2-05).
        candidate_id: When set, only that candidate's attempts are considered.

    Returns:
        Pairs of ``(progress, assessment)`` that should be auto-submitted.
    """
    stmt = (
        select(CandidateProgress, Assessment, func.now().label("db_now"))
        .join(Assessment, Assessment.id == CandidateProgress.assessment_id)
        .where(
            CandidateProgress.status == IN_PROGRESS_STATUS,
            CandidateProgress.started_at.is_not(None),
        )
        .options(defer(Assessment.questions))
    )
    if candidate_id is not None:
        stmt = stmt.where(CandidateProgress.candidate_id == candidate_id)
    rows = (await session.execute(stmt)).all()
    expired: list[tuple[CandidateProgress, Assessment]] = []
    for progress, assessment, db_now in rows:
        clock = now or _aware(db_now) or _utcnow()
        if is_display_expired(assessment, progress, clock):
            expired.append((progress, assessment))
    return expired


def _aware(value: object) -> datetime | None:
    """Timezone-aware UTC copy of a DB timestamp; None for non-datetimes."""
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


async def finalize_one_expired(
    session: AsyncSession,
    *,
    candidate: Candidate,
    assessment_id: UUID,
    completed_at: datetime | None = None,
) -> bool:
    """Finalize one expired attempt via the normal submit path.

    ``submit_test`` takes ``FOR UPDATE`` and transitions ``IN_PROGRESS`` →
    ``COMPLETED``, so concurrent client/worker calls never double-submit.

    Args:
        session: Async database session.
        candidate: Candidate who owns the attempt.
        assessment_id: Timed module that has passed its deadline.
        completed_at: Optional stamp (defaults to now; pass ``expires_at`` for
            server auto-finalize audit fidelity).

    Returns:
        ``True`` when this call transitioned the row to ``COMPLETED``;
        ``False`` when another worker already finalized it.
    """
    try:
        progress, _package_complete, _company, assessment_name = (
            await CandidateService.submit_test(
                session,
                candidate,
                assessment_id,
                pending_responses=None,
                client_duration_seconds=None,
                completed_at=completed_at,
            )
        )
    except AssessmentAlreadySubmittedError:
        return False
    if progress is not None:
        counts = await _answer_counts(session, candidate.id, assessment_id)
        if counts is not None:
            answered, total = counts
            all_answered = all_questions_answered(answered, total)
            # Stored status is COMPLETED either way; HR/report views derive
            # ``completed`` vs ``time_up`` from these same counts.
            logger.info(
                "assessment_auto_submitted candidate_id=%s assessment_id=%s "
                "answered=%s total=%s all_answered=%s status=%s",
                candidate.id,
                assessment_id,
                answered,
                total,
                all_answered,
                "completed" if all_answered else "time_up",
            )
        # No request here (worker / sweep): inherit session id + device
        # telemetry from the portal session the attempt ran in.
        portal_session = await session_for_event(
            session, candidate.id, progress.started_at or progress.completed_at
        )
        await record_session_event(
            session,
            corporate_id=candidate.corporate_id,
            candidate_id=candidate.id,
            event_type=MODULE_TIMEOUT,
            assessment_id=assessment_id,
            assessment_name=assessment_name,
            duration_seconds=duration_from_progress(progress),
            occurred_at=progress.completed_at,
            commit=True,
            **session_telemetry(portal_session),
        )
    return progress is not None


async def finalize_expired_assessment(
    session: AsyncSession,
    candidate_id: UUID,
    *,
    assessment_id: UUID | None = None,
    now: datetime | None = None,
    enqueue: bool = True,
) -> list[tuple[UUID, UUID]]:
    """Finalize expired timed attempts for one candidate (idempotent).

    Args:
        session: Async database session.
        candidate_id: Candidate whose attempts to scan.
        assessment_id: Optional single module filter.
        now: Clock override for tests.
        enqueue: When True, queue post-submit scoring for each new completion.

    Returns:
        ``(candidate_id, assessment_id)`` pairs newly marked completed.
    """
    expired = await list_expired_in_progress(
        session, now=now, candidate_id=candidate_id
    )
    if assessment_id is not None:
        expired = [(p, a) for p, a in expired if p.assessment_id == assessment_id]
    if not expired:
        return []

    candidate = (
        await session.execute(
            select(Candidate).where(
                Candidate.id == candidate_id,
                Candidate.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if candidate is None:
        return []

    finalized: list[tuple[UUID, UUID]] = []
    for progress, _assessment in expired:
        stamp = getattr(progress, "expires_at", None) or (now or request_clock(session))
        claimed = await finalize_one_expired(
            session,
            candidate=candidate,
            assessment_id=progress.assessment_id,
            completed_at=stamp,
        )
        if not claimed:
            continue
        pair = (candidate.id, progress.assessment_id)
        finalized.append(pair)
        if enqueue:
            await enqueue_finalize_and_score_ai(candidate.id, progress.assessment_id)
        logger.info(
            "assessment_auto_finalized candidate_id=%s assessment_id=%s",
            candidate.id,
            progress.assessment_id,
        )
    return finalized


async def claim_expired_in_progress(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    limit: int = EXPIRY_SWEEP_BATCH_LIMIT,
) -> list[CandidateProgress]:
    """Lock up to ``limit`` expired ``IN_PROGRESS`` rows, skipping busy ones.

    Uses the partial index on ``expires_at`` (status = IN_PROGRESS) instead of
    loading every in-progress attempt. ``SKIP LOCKED`` passes over rows that an
    autosave / submit currently holds; that request finalizes them itself, or
    the next sweep does. The locks only last until the first per-row commit;
    double-finalize is prevented by ``submit_test``'s own ``FOR UPDATE``.

    Args:
        session: Async database session.
        now: Clock override for tests; defaults to the database ``now()`` so
            app-node clock skew cannot move the deadline.
        limit: Max rows per sweep.

    Returns:
        Locked progress rows, earliest deadline first.
    """
    cutoff = now if now is not None else func.now()
    stmt = (
        select(CandidateProgress)
        .where(
            CandidateProgress.status == IN_PROGRESS_STATUS,
            CandidateProgress.expires_at.is_not(None),
            CandidateProgress.expires_at <= cutoff,
        )
        .order_by(CandidateProgress.expires_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    return list((await session.execute(stmt)).scalars().all())


async def finalize_expired_assessments(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    enqueue: bool = True,
    limit: int = EXPIRY_SWEEP_BATCH_LIMIT,
) -> list[tuple[UUID, UUID]]:
    """Idempotently complete expired ``IN_PROGRESS`` timed attempts (one batch).

    Uses the same scoring / Gemini / PDF pipeline as a normal candidate
    submit (``enqueue_finalize_and_score_ai``). Each row is isolated: an
    error on one attempt is logged and the sweep moves on.

    Args:
        session: Async database session (``submit_test`` commits per row).
        now: Clock override for tests.
        enqueue: When True, queue post-submit scoring for each new completion.
        limit: Max rows handled in this batch.

    Returns:
        ``(candidate_id, assessment_id)`` pairs newly marked completed.
    """
    expired = await claim_expired_in_progress(session, now=now, limit=limit)
    if not expired:
        return []

    candidate_ids = {progress.candidate_id for progress in expired}
    candidates = (
        await session.execute(
            select(Candidate).where(
                Candidate.id.in_(tuple(candidate_ids)),
                Candidate.deleted_at.is_(None),
            )
        )
    ).scalars().all()
    by_id = {c.id: c for c in candidates}

    finalized: list[tuple[UUID, UUID]] = []
    for progress in expired:
        candidate_id = progress.candidate_id
        assessment_id = progress.assessment_id
        candidate = by_id.get(candidate_id)
        if candidate is None:
            logger.warning(
                "expiry_skip_missing_candidate progress_id=%s candidate_id=%s",
                progress.id,
                candidate_id,
            )
            continue
        stamp = getattr(progress, "expires_at", None) or (now or request_clock(session))
        try:
            claimed = await finalize_one_expired(
                session,
                candidate=candidate,
                assessment_id=assessment_id,
                completed_at=stamp,
            )
            if not claimed:
                continue
            finalized.append((candidate.id, assessment_id))
            if enqueue:
                await enqueue_finalize_and_score_ai(candidate.id, assessment_id)
        except Exception:
            # One poisoned row (closed package, deleted module, ...) must
            # never stop the rest of the batch.
            logger.exception(
                "expiry_finalize_row_failed candidate_id=%s assessment_id=%s",
                candidate_id,
                assessment_id,
                extra={"event": "expiry_finalize_row_failed"},
            )
            with contextlib.suppress(Exception):
                await session.rollback()
            continue
        logger.info(
            "assessment_auto_finalized candidate_id=%s assessment_id=%s",
            candidate.id,
            assessment_id,
        )
    return finalized


async def ensure_expired_assessments_finalized() -> int:
    """Best-effort sweep in its own session (ARQ cron / ops endpoint).

    Returns:
        Number of assessments newly finalized, or 0 on failure.
    """
    try:
        async with SessionLocal() as session:
            finalized = await finalize_expired_assessments(session, enqueue=True)
        return len(finalized)
    except Exception:
        logger.exception(
            "finalize_expired_sweep_failed",
            extra={"event": "finalize_expired_sweep_failed"},
        )
        return 0


async def run_expiry_sweep_loop(
    *,
    interval_seconds: float = EXPIRY_SWEEP_INTERVAL_SECONDS,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Background loop: finalize expired attempts every ``interval_seconds``.

    Args:
        interval_seconds: Sleep between sweeps (30–60s recommended).
        stop_event: Optional event that ends the loop when set.
    """
    stop = stop_event or asyncio.Event()
    logger.info(
        "expiry_sweep_loop_started interval_s=%s",
        interval_seconds,
        extra={"event": "expiry_sweep_loop_started"},
    )
    while not stop.is_set():
        await ensure_expired_assessments_finalized()
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
        except asyncio.TimeoutError:
            continue
    logger.info("expiry_sweep_loop_stopped", extra={"event": "expiry_sweep_loop_stopped"})


# --- Package deadline sweep ---------------------------------------------------

# Packages whose close_time passed within this window are (re)checked each tick;
# older ones fall back to the on-open report refresh.
DEADLINE_SWEEP_LOOKBACK = timedelta(days=7)
# Redis claim outlives the lookback so a package is swept once per deadline.
DEADLINE_SWEEP_KEY_TTL_SECONDS = int((DEADLINE_SWEEP_LOOKBACK + timedelta(days=1)).total_seconds())


def deadline_sweep_key(package_id: UUID, close_time: datetime) -> str:
    """Redis claim key: one sweep per (package, deadline).

    Extending or changing ``close_time`` yields a new key, so the package is
    swept again when the new deadline passes.
    """
    stamp = (_aware(close_time) or close_time).timestamp()
    return f"deadline-swept:{package_id}:{int(stamp)}"


async def list_recently_closed_packages(
    session: AsyncSession, *, lookback: timedelta = DEADLINE_SWEEP_LOOKBACK
) -> list[tuple[UUID, datetime]]:
    """Published, active packages whose ``close_time`` passed within ``lookback``.

    Args:
        session: Async database session.
        lookback: How far back to look (database clock).

    Returns:
        ``(package_id, close_time)`` pairs, oldest deadline first.
    """
    stmt = (
        select(Package.id, Package.close_time)
        .where(
            Package.close_time.is_not(None),
            Package.close_time <= func.now(),
            Package.close_time > func.now() - lookback,
            Package.status == "published",
            Package.is_active.is_(True),
        )
        .order_by(Package.close_time)
    )
    return [(pid, close) for pid, close in (await session.execute(stmt)).all()]


async def closed_package_candidates(
    session: AsyncSession, package_id: UUID
) -> tuple[list[UUID], list[UUID]]:
    """Candidates needing deadline work in one closed package (one query).

    Args:
        session: Async database session.
        package_id: Package whose deadline just passed.

    Returns:
        ``(with_in_progress, partial)``: candidates holding any IN_PROGRESS
        attempt (possible stuck timer), and candidates with
        ``1 <= completed < total`` modules (Incomplete with a report).
    """
    total = (
        select(func.count(Assessment.id))
        .where(Assessment.package_id == package_id)
        .scalar_subquery()
    )
    stmt = (
        select(
            Candidate.id,
            func.count(CandidateProgress.id).filter(
                CandidateProgress.status == COMPLETED_STATUS
            ),
            func.count(CandidateProgress.id).filter(
                CandidateProgress.status == IN_PROGRESS_STATUS
            ),
            total,
        )
        .select_from(Candidate)
        .outerjoin(CandidateProgress, CandidateProgress.candidate_id == Candidate.id)
        .where(Candidate.package_id == package_id, Candidate.deleted_at.is_(None))
        .group_by(Candidate.id)
    )
    with_in_progress: list[UUID] = []
    partial: list[UUID] = []
    for cand_id, completed, in_progress, total_modules in (await session.execute(stmt)).all():
        completed, in_progress, total_modules = (
            int(completed or 0),
            int(in_progress or 0),
            int(total_modules or 0),
        )
        if in_progress:
            with_in_progress.append(cand_id)
        if 1 <= completed < total_modules:
            partial.append(cand_id)
    return with_in_progress, partial


async def process_closed_package(
    session: AsyncSession, package_id: UUID
) -> tuple[int, int]:
    """Finalize stuck timers and queue evaluation for a just-closed package.

    a) Every candidate with an IN_PROGRESS attempt goes through
       ``finalize_expired_assessment`` (covers legacy rows with no
       ``expires_at``); time-up modules finalize at their own deadline and
       are scored. Untimed attempts are left alone: candidates may still
       finish started work after the deadline (``ensure_portal_window``),
       and that submit re-triggers scoring + synthesis.
    b) Every Incomplete candidate with >= 1 finished module gets a report
       refresh (technical backfill, JD synthesis, PDF prewarm, snapshot).

    Args:
        session: Async database session.
        package_id: Package whose ``close_time`` passed.

    Returns:
        ``(finalized_modules, refreshes_queued)``.
    """
    with_in_progress, partial = await closed_package_candidates(session, package_id)
    finalized = 0
    scoring_queued: set[UUID] = set()
    for cand_id in with_in_progress:
        newly = await finalize_expired_assessment(session, cand_id, enqueue=True)
        if newly:
            # finalize_and_score_ai scores the time-up module, then runs
            # synthesis + PDF prewarm itself. A parallel refresh would
            # synthesize first and spend a capped attempt on stale inputs.
            scoring_queued.add(cand_id)
        finalized += len(newly)
    queued = 0
    for cand_id in partial:
        if cand_id in scoring_queued:
            continue
        await enqueue_refresh_report_synthesis(cand_id, await_inline=False)
        queued += 1
    return finalized, queued


async def sweep_closed_packages(redis: Any) -> dict[str, int]:
    """Evaluate partially completed candidates as soon as a deadline passes.

    Runs every minute (ARQ cron). Each ``(package, close_time)`` is claimed
    with ``SET NX`` in Redis, so a deadline is processed exactly once across
    workers; a failure releases the claim for the next tick. Synthesis and
    PDF caches key on released scores, so nothing stale survives the
    deadline.

    Args:
        redis: ARQ Redis pool (``ctx["redis"]``).

    Returns:
        Counts of packages swept, modules finalized, and refreshes queued.
    """
    totals = {"packages": 0, "finalized": 0, "queued": 0}
    async with SessionLocal() as session:
        packages = await list_recently_closed_packages(session)
    for package_id, close_time in packages:
        key = deadline_sweep_key(package_id, close_time)
        if not await redis.set(key, "1", nx=True, ex=DEADLINE_SWEEP_KEY_TTL_SECONDS):
            continue
        try:
            async with SessionLocal() as session:
                finalized, queued = await process_closed_package(session, package_id)
        except Exception:
            logger.exception(
                "deadline_sweep_package_failed package_id=%s",
                package_id,
                extra={"event": "deadline_sweep_package_failed"},
            )
            with contextlib.suppress(Exception):
                await redis.delete(key)
            continue
        totals["packages"] += 1
        totals["finalized"] += finalized
        totals["queued"] += queued
        logger.info(
            "deadline_sweep_package package_id=%s finalized=%s queued=%s",
            package_id,
            finalized,
            queued,
            extra={"event": "deadline_sweep_package"},
        )
    return totals
