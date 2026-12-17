"""Background helpers that need their own DB session."""
from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import UUID

from app.database import SessionLocal
from app.models.assessment import Assessment
from app.models.candidate import Candidate
from app.models.candidate_progress import CandidateProgress
from app.models.candidate_response import CandidateResponse
from app.models.corporate import Corporate
from app.services.candidate_service import CandidateService
from app.services.email_service import EmailService
from app.services.gemini_client import background_retry_profile
from app.services.jd_scoring import FAILED_RETRY_COOLDOWN
from app.services.package_service import PackageService
from app.services.technical_eval import TechnicalEvalService
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

# Per-candidate count of running AI jobs. In-process only, matching the
# single-worker assumption already made by ``app.security.RateLimiter``; with
# several workers a duplicate run costs one extra Gemini call but stays
# correct because writes are keyed on the synthesis cache digest.
_ai_jobs_inflight: dict[UUID, int] = {}
# Monotonic time of the last view-triggered refresh. Failed technical grades
# stay "missing" so they can be retried; without this cooldown every report
# poll would re-queue a Gemini grading run for a persistently failing item.
_last_view_refresh: dict[UUID, float] = {}


@contextmanager
def _track_ai_job(candidate_id: UUID) -> Iterator[None]:
    _ai_jobs_inflight[candidate_id] = _ai_jobs_inflight.get(candidate_id, 0) + 1
    try:
        yield
    finally:
        remaining = _ai_jobs_inflight.get(candidate_id, 1) - 1
        if remaining <= 0:
            _ai_jobs_inflight.pop(candidate_id, None)
        else:
            _ai_jobs_inflight[candidate_id] = remaining


def is_ai_job_inflight(candidate_id: UUID) -> bool:
    """Whether a grading or synthesis job is currently running for a candidate.

    Args:
        candidate_id: Candidate to check.

    Returns:
        True while ``score_ai_for_candidate`` or ``refresh_report_synthesis``
        is running for this candidate in this process.
    """
    return _ai_jobs_inflight.get(candidate_id, 0) > 0


def claim_report_refresh(candidate_id: UUID, *, now: float | None = None) -> bool:
    """Reserve a view-triggered refresh slot for a candidate.

    Args:
        candidate_id: Candidate whose report is being viewed.
        now: Monotonic clock override (tests).

    Returns:
        True when the caller should queue ``refresh_report_synthesis``; False
        when a job is already running or one was queued within the cooldown.
    """
    if is_ai_job_inflight(candidate_id):
        return False
    current = time.monotonic() if now is None else now
    cooldown = FAILED_RETRY_COOLDOWN.total_seconds()
    for key, claimed_at in list(_last_view_refresh.items()):
        if current - claimed_at >= cooldown:
            _last_view_refresh.pop(key, None)
    if candidate_id in _last_view_refresh:
        return False
    _last_view_refresh[candidate_id] = current
    return True


# Reconciler: COMPLETED rows with no score_details after this grace are
# assumed lost (failed job, Redis blip, restart) and re-queued.
UNSCORED_GRACE = timedelta(minutes=2)
UNSCORED_BATCH_LIMIT = 200


async def find_unscored_completed(
    *,
    lookback: timedelta,
    now: datetime | None = None,
    limit: int = UNSCORED_BATCH_LIMIT,
) -> list[tuple[UUID, UUID]]:
    """List COMPLETED attempts that never got core scores.

    Only rows completed between ``now - lookback`` and ``now - UNSCORED_GRACE``
    are considered: the grace leaves the normal post-submit job time to run,
    and the lookback keeps historical (pre-scoring-v2) rows from being
    re-scored in bulk.

    Args:
        lookback: How far back to look for unscored completions.
        now: Clock override for tests.
        limit: Max rows returned per call.

    Returns:
        ``(candidate_id, assessment_id)`` pairs, oldest completion first.
    """
    current = now or datetime.now(timezone.utc)
    stmt = (
        select(CandidateProgress.candidate_id, CandidateProgress.assessment_id)
        .join(Candidate, Candidate.id == CandidateProgress.candidate_id)
        .where(
            CandidateProgress.status == "COMPLETED",
            # SQL NULL, or JSON 'null' (HR reset writes None through a JSONB
            # bind, which stores the JSON literal rather than SQL NULL).
            or_(
                CandidateProgress.score_details.is_(None),
                func.jsonb_typeof(CandidateProgress.score_details) == "null",
            ),
            CandidateProgress.completed_at.is_not(None),
            CandidateProgress.completed_at >= current - lookback,
            CandidateProgress.completed_at <= current - UNSCORED_GRACE,
            Candidate.deleted_at.is_(None),
        )
        .order_by(CandidateProgress.completed_at)
        .limit(limit)
    )
    async with SessionLocal() as session:
        rows = (await session.execute(stmt)).all()
    return [(row[0], row[1]) for row in rows]


class ScoringFailedError(Exception):
    """Core scoring failed for one submitted module; safe to retry."""

    def __init__(self, candidate_id: UUID, assessment_id: UUID) -> None:
        super().__init__(
            f"core scoring failed candidate_id={candidate_id} "
            f"assessment_id={assessment_id}"
        )
        self.candidate_id = candidate_id
        self.assessment_id = assessment_id


async def finalize_and_score_ai(
    candidate_id: UUID, assessment_id: UUID
) -> None:
    """Apply core scores, grade technical items, then queue report synthesis.

    Core facet scoring is deferred from the submit HTTP path so candidates
    get a fast 200. This task persists scores, grades open-ended technical
    items, and only then queues the single ``refresh:{cand}`` synthesis job
    (the submit route no longer queues its own), so synthesis always sees
    settled inputs.

    Args:
        candidate_id: Candidate who just submitted.
        assessment_id: Assessment that was submitted.

    Raises:
        ScoringFailedError: Core scoring failed; later stages did not run.
    """
    async with SessionLocal() as session:
        candidate = await CandidateService.get_candidate(session, candidate_id)
        if not candidate:
            logger.warning("finalize_missing_candidate id=%s", candidate_id)
            return
        try:
            await CandidateService.finalize_submission_scores(
                session, candidate, assessment_id
            )
        except Exception as exc:
            logger.exception(
                "finalize_scores_failed candidate_id=%s assessment_id=%s",
                candidate_id,
                assessment_id,
                extra={"event": "finalize_scores_failed"},
            )
            # Stop here: AI grading, the HR email and the PDF all depend on
            # core scores. The ARQ task retries; the reconciler cron catches
            # anything that still ends up COMPLETED without score_details.
            raise ScoringFailedError(candidate_id, assessment_id) from exc

    await score_ai_for_candidate(candidate_id, assessment_id)
    await notify_hr_if_package_complete(candidate_id)
    await prewarm_report_pdf(candidate_id)


async def notify_hr_if_package_complete(candidate_id: UUID) -> None:
    """Send the HR completion email only after the full package is done.

    Kept off the submit hot path so package/corporate lookups never delay
    the candidate's HTTP response.

    Args:
        candidate_id: Candidate who just submitted a module.
    """
    async with SessionLocal() as session:
        try:
            candidate = await CandidateService.get_candidate(session, candidate_id)
            if not candidate:
                return
            if not await CandidateService.is_package_complete(session, candidate):
                return
            package = await PackageService.get_package(session, candidate.package_id)
            corporate = (
                await session.execute(
                    select(Corporate).where(Corporate.id == candidate.corporate_id)
                )
            ).scalar_one_or_none()
            if not corporate or not corporate.contact_email:
                return
            # P2-02: claim the one-shot flag before SES so two modules
            # finalized close together (sweep, retries, reconciler) send
            # exactly one email.
            if not await claim_hr_notification(session, candidate_id):
                logger.info(
                    "hr_completion_email_already_sent candidate_id=%s", candidate_id
                )
                return
            sent = False
            try:
                sent = await EmailService.send_hr_completion_email(
                    corporate.contact_email,
                    candidate_name=candidate.full_name,
                    candidate_email=candidate.email,
                    package_title=package.title if package else "assessment package",
                    hr_name=corporate.name,
                    candidate_id=candidate.id,
                )
            finally:
                if not sent:
                    # Unclaim so the next finalize / reconciler run can retry.
                    await release_hr_notification(session, candidate_id)
        except Exception:
            logger.exception("hr_completion_email_failed candidate_id=%s", candidate_id)


async def claim_hr_notification(session: AsyncSession, candidate_id: UUID) -> bool:
    """Atomically mark the HR completion email as sent (P2-02).

    ``UPDATE ... WHERE hr_notified_at IS NULL RETURNING`` lets exactly one
    concurrent caller win; the row lock serializes the rest, which then see
    the stamp and match nothing.

    Args:
        session: Async database session (committed here).
        candidate_id: Candidate whose package just completed.

    Returns:
        True when this caller claimed the send.
    """
    claimed = (
        await session.execute(
            update(Candidate)
            .where(Candidate.id == candidate_id, Candidate.hr_notified_at.is_(None))
            .values(hr_notified_at=func.now())
            .returning(Candidate.id)
        )
    ).scalar_one_or_none()
    await session.commit()
    return claimed is not None


async def release_hr_notification(session: AsyncSession, candidate_id: UUID) -> None:
    """Clear a claimed HR-notified stamp after a failed send.

    Args:
        session: Async database session (committed here).
        candidate_id: Candidate whose claim should be released.
    """
    try:
        await session.rollback()
        await session.execute(
            update(Candidate)
            .where(Candidate.id == candidate_id)
            .values(hr_notified_at=None)
        )
        await session.commit()
    except Exception:
        logger.exception("hr_notification_release_failed candidate_id=%s", candidate_id)


async def score_ai_for_candidate(
    candidate_id: UUID, assessment_id: UUID | None = None
) -> None:
    """Grade custom technical items, then queue the single synthesis run.

    Runs after test submit without blocking the candidate. Technical items are
    graded concurrently (``GEMINI_GRADING_CONCURRENCY``). Synthesis is never run inline here:
    once grading has settled the inputs (and so the synthesis cache key), the
    one ``refresh:{cand}`` job is queued, and only when the report is ready.
    Running it inline raced a separately queued refresh job and spent two
    capped attempts on one submission.

    Args:
        candidate_id: Candidate who just submitted.
        assessment_id: Assessment that was submitted (item-level Gemini).
    """
    with _track_ai_job(candidate_id), background_retry_profile():
        async with SessionLocal() as session:
            candidate = await CandidateService.get_candidate(session, candidate_id)
            if not candidate:
                logger.warning("ai_background_missing_candidate id=%s", candidate_id)
                return
            try:
                if assessment_id is not None:
                    started = time.perf_counter()
                    await CandidateService.evaluate_technical_if_needed(
                        session, candidate, assessment_id
                    )
                    logger.info(
                        "technical_grading_done candidate_id=%s assessment_id=%s "
                        "duration_ms=%s",
                        candidate_id,
                        assessment_id,
                        _elapsed_ms(started),
                    )
            except Exception:
                logger.exception(
                    "technical_eval_background_failed candidate_id=%s assessment_id=%s",
                    candidate_id,
                    assessment_id,
                )
    # Outside ``_track_ai_job``: without Redis the refresh runs inline and
    # would otherwise see this job as in flight and skip.
    await queue_report_synthesis_if_ready(
        candidate_id,
        rerun_token=f"finalize-{assessment_id}" if assessment_id else "finalize",
    )


async def queue_report_synthesis_if_ready(
    candidate_id: UUID, *, rerun_token: str = "finalize"
) -> bool:
    """Queue ``refresh_report_synthesis`` once the report is ready. Never raises.

    Without Redis the refresh runs inline (we are already off the request
    path). If ``refresh:{cand}`` is deduped because a refresh is queued, running
    or finished within ``keep_result``, a deferred follow-up is queued so the
    settled inputs are still synthesized (a cache hit costs nothing).

    Args:
        candidate_id: Candidate whose scores were just finalized.
        rerun_token: Distinguishes the deferred follow-up job id.

    Returns:
        True when a synthesis run was queued or run.
    """
    from app.jobs.enqueue import enqueue_refresh_report_synthesis
    from app.jobs.settings import get_arq_pool

    try:
        async with SessionLocal() as session:
            candidate = await CandidateService.get_candidate(session, candidate_id)
            if not candidate or not await CandidateService.is_report_ready(
                session, candidate
            ):
                return False
        job = await enqueue_refresh_report_synthesis(candidate_id)
        if job is None and get_arq_pool() is not None:
            await _queue_refresh_rerun(candidate_id, token=rerun_token)
        return True
    except Exception:
        logger.exception(
            "report_synthesis_queue_failed candidate_id=%s", candidate_id
        )
        return False


async def refresh_report_synthesis(candidate_id: UUID) -> None:
    """Regenerate missing technical grades and the report synthesis off the request path.

    Queued by ``finalize_and_score_ai`` once a ready report's scores and
    technical grades are settled, by the closed-package sweep, and when a
    report view finds the cached synthesis missing, stale, or failed. Technical grades run first
    because the synthesis cache key covers technical scores; grading afterwards
    would immediately invalidate the narrative. Skips when another AI job for
    this candidate is
    already running so report polling cannot stack duplicate Gemini calls.

    Args:
        candidate_id: Candidate whose report is being viewed.
    """
    if is_ai_job_inflight(candidate_id):
        logger.info("report_synthesis_refresh_skipped_inflight candidate_id=%s", candidate_id)
        # The request would otherwise be lost (P2-03): try again shortly.
        await _queue_refresh_rerun(
            candidate_id, token=f"inflight-{int(time.time()) // REFRESH_RERUN_BUCKET_SECONDS}"
        )
        return
    refresh_started = time.perf_counter()
    try:
        synthesized_digest: str | None = None
        with _track_ai_job(candidate_id), background_retry_profile():
            async with SessionLocal() as session:
                candidate = await CandidateService.get_candidate(session, candidate_id)
                if not candidate:
                    logger.warning("report_synthesis_refresh_missing_candidate id=%s", candidate_id)
                    return
                try:
                    assessments = list(
                        (
                            await session.execute(
                                select(Assessment)
                                .where(Assessment.package_id == candidate.package_id)
                                .order_by(Assessment.position)
                            )
                        ).scalars().all()
                    )
                    responses = (
                        await session.execute(
                            select(CandidateResponse).where(
                                CandidateResponse.candidate_id == candidate.id
                            )
                        )
                    ).scalars().all()
                    responses_by_assessment: dict[UUID, dict[str, object]] = {}
                    for row in responses:
                        responses_by_assessment.setdefault(row.assessment_id, {})[
                            str(row.question_id)
                        ] = row.response
                    if TechnicalEvalService.has_missing_open_evals(
                        assessments, responses_by_assessment
                    ):
                        progress_rows = list(
                            (
                                await session.execute(
                                    select(CandidateProgress).where(
                                        CandidateProgress.candidate_id == candidate.id
                                    )
                                )
                            ).scalars().all()
                        )
                        grading_started = time.perf_counter()
                        stored = await TechnicalEvalService.evaluate_candidate(
                            session,
                            candidate=candidate,
                            assessments=assessments,
                            progress_rows=progress_rows,
                        )
                        logger.info(
                            "report_technical_grading_done candidate_id=%s stored=%s "
                            "duration_ms=%s",
                            candidate_id,
                            stored,
                            _elapsed_ms(grading_started),
                        )
                except Exception:
                    logger.exception(
                        "report_technical_backfill_failed candidate_id=%s", candidate_id
                    )
                    await session.rollback()
            # Separate short-lived session for JD so grading work cannot leave a
            # transaction open across Gemini synthesis.
            async with SessionLocal() as session:
                candidate = await CandidateService.get_candidate(session, candidate_id)
                if not candidate:
                    return
                synthesized_digest = await _input_digest(session, candidate)
                synthesis_started = time.perf_counter()
                try:
                    await CandidateService.evaluate_jd_if_package_complete(session, candidate)
                except Exception:
                    logger.exception(
                        "report_synthesis_failed",
                        extra={"candidate_id": str(candidate_id)},
                    )
                # Attempt count: ``report_synthesis_run_done`` (jd_scoring) for the
                # same candidate_id, logged where the completion counter lives.
                logger.info(
                    "report_jd_synthesis_done candidate_id=%s duration_ms=%s",
                    candidate_id,
                    _elapsed_ms(synthesis_started),
                )
        await prewarm_report_pdf(candidate_id)
        await _rerun_if_inputs_changed(candidate_id, synthesized_digest)
    finally:
        logger.info(
            "report_synthesis_refresh_done candidate_id=%s duration_ms=%s",
            candidate_id,
            _elapsed_ms(refresh_started),
        )


def _elapsed_ms(started: float) -> int:
    """Milliseconds since ``started`` (a ``time.perf_counter()`` reading)."""
    return int((time.perf_counter() - started) * 1000)


# Follow-up refreshes after an in-flight skip share one job per time bucket.
REFRESH_RERUN_BUCKET_SECONDS = 30


async def _input_digest(session: AsyncSession, candidate: Candidate) -> str | None:
    """Current synthesis input digest; None on any error (never blocks a run)."""
    from app.services.jd_scoring import JdScoringService

    try:
        return await JdScoringService.current_input_digest(session, candidate=candidate)
    except Exception:
        logger.exception("report_input_digest_failed candidate_id=%s", candidate.id)
        with contextlib.suppress(Exception):
            await session.rollback()
        return None


async def _queue_refresh_rerun(candidate_id: UUID, *, token: str) -> None:
    """Queue a deferred follow-up refresh; failures are logged, never raised."""
    from app.jobs.enqueue import enqueue_refresh_report_synthesis_rerun

    try:
        await enqueue_refresh_report_synthesis_rerun(candidate_id, token=token)
    except Exception:
        logger.exception("report_refresh_rerun_failed candidate_id=%s", candidate_id)


async def _rerun_if_inputs_changed(
    candidate_id: UUID, synthesized_digest: str | None
) -> None:
    """Re-queue the refresh when inputs moved while this run was synthesizing.

    A ``refresh:{cand}`` requested during a running refresh is deduped by ARQ
    (the running job owns the id), so without this the newer scores would
    never be synthesized until someone re-opened the report (P2-03).

    Args:
        candidate_id: Candidate just refreshed.
        synthesized_digest: Input digest the synthesis ran against (None when
            the package had no JD / no completed modules or lookup failed).
    """
    if synthesized_digest is None:
        return
    async with SessionLocal() as session:
        candidate = await CandidateService.get_candidate(session, candidate_id)
        if candidate is None:
            return
        current = await _input_digest(session, candidate)
    if current is None or current == synthesized_digest:
        return
    logger.info(
        "report_synthesis_inputs_changed candidate_id=%s", candidate_id,
        extra={"event": "report_synthesis_inputs_changed"},
    )
    await _queue_refresh_rerun(candidate_id, token=current[:16])


async def prewarm_report_pdf(candidate_id: UUID) -> None:
    """Compile and cache the MindQ Report PDF once the report is ready.

    Runs after scoring / synthesis so HR and candidate downloads hit storage
    instead of waiting on WeasyPrint. Ready means the package is complete, or
    its deadline passed with >= 1 finished module (Incomplete). No-ops
    otherwise, or while the narrative is still generating (that payload would
    churn the cache key).

    Args:
        candidate_id: Candidate whose package may just have finished.
    """
    from app.api.v1.candidate_reports import assemble_technical_report_data
    from app.services.report_cache import report_cache_key
    from app.services.report_pdf import render_and_store_report
    from app.services.report_snapshot import upsert_report_snapshot

    try:
        async with SessionLocal() as session:
            candidate = await CandidateService.get_candidate(session, candidate_id)
            if not candidate:
                return
            if not await CandidateService.is_report_ready(session, candidate):
                return
            # Always assemble fresh here so the snapshot and PDF reflect the
            # latest scores / narrative (bypass read_report_snapshot). Never
            # enqueue more LLM work from the warmer itself.
            report = await assemble_technical_report_data(
                session, candidate, queue_refresh=False
            )
            if report.synthesis_status == "generating":
                logger.info(
                    "report_pdf_prewarm_skipped_generating candidate_id=%s", candidate_id
                )
                return
            await upsert_report_snapshot(session, candidate, report)
            await render_and_store_report(
                report,
                corporate_id=candidate.corporate_id,
                candidate_id=candidate.id,
                portal="admin",
            )
            logger.info(
                "report_pdf_prewarm_ok candidate_id=%s cache_key=%s",
                candidate_id,
                report_cache_key(report).key[:12],
            )
    except Exception:
        logger.exception("report_pdf_prewarm_failed candidate_id=%s", candidate_id)


async def score_jd_for_candidate(candidate_id: UUID) -> None:
    """Backward-compatible alias used by older call sites."""
    await score_ai_for_candidate(candidate_id)
