from uuid import UUID
from typing import NoReturn
import logging
import time
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from app.database import get_db, retry_on_deadlock
from app.jobs.enqueue import (
    enqueue_finalize_and_score_ai,
    enqueue_finalize_expired_assessment,
    enqueue_refresh_report_synthesis,
)
from app.models.candidate import Candidate
from app.schemas.candidate import CandidateTestResponse
from app.schemas.response import ResponseSave, ResponseSubmit
from app.services.candidate_service import (
    CandidateService,
    assessment_duration_seconds,
    request_clock,
)
from app.services.runner_payload import (
    build_runner_payload,
    remaining_seconds,
    strict_deadline,
    write_remaining_seconds,
)
from app.services.session_log import LOGOUT, MODULE_START, record_session_event
from app.auth import candidate_session_id_from_authorization, get_current_candidate
from app.models.candidate_session import REASON_USER_LOGOUT, SESSION_LOGGED_OUT
from app.services.candidate_sessions import close_session
from app.services.candidate_session_lock import clear_device_session
from app.exceptions import (
    AssessmentAlreadySubmittedError,
    AssessmentNotFoundError,
    AssessmentNotStartedError,
    AssessmentTimeExpiredError,
    PackageClosedError,
    PackageNotOpenError,
    UnknownQuestionError,
)

logger = logging.getLogger("app.candidate")

router = APIRouter()


def _raise_integrity(exc: Exception) -> NoReturn:
    if isinstance(exc, AssessmentNotFoundError):
        raise HTTPException(status_code=404, detail="Test not found") from exc
    if isinstance(exc, AssessmentAlreadySubmittedError):
        raise HTTPException(
            status_code=409, detail={"code": exc.code, "message": exc.detail}
        ) from exc
    if isinstance(exc, AssessmentTimeExpiredError):
        raise HTTPException(
            status_code=409, detail={"code": "TIME_EXPIRED", "message": exc.detail}
        ) from exc
    if isinstance(exc, AssessmentNotStartedError):
        raise HTTPException(
            status_code=409, detail={"code": exc.code, "message": exc.detail}
        ) from exc
    if isinstance(exc, (PackageNotOpenError, PackageClosedError)):
        raise HTTPException(
            status_code=403, detail={"code": exc.code, "message": exc.detail}
        ) from exc
    if isinstance(exc, UnknownQuestionError):
        raise HTTPException(
            status_code=422, detail={"code": exc.code, "message": exc.detail}
        ) from exc
    raise exc


@router.post("/logout")
async def logout_candidate(
    request: Request,
    candidate: Candidate = Depends(get_current_candidate),
    db: AsyncSession = Depends(get_db),
):
    """End the portal session (LOGGED_OUT / USER_LOGOUT) and release the device lock.

    The logout instant is DB ``now()``; a LOGOUT audit row records the
    session length. Tokens minted before sessions existed (no ``sid``) just
    release the lock.

    Args:
        request: Incoming request (bearer token, device headers).
        candidate: Authenticated candidate from the bearer token.
        db: Async database session.

    Returns:
        Empty success payload.
    """
    session_id = candidate_session_id_from_authorization(request.headers.get("Authorization"))
    if session_id is not None:
        ended = await close_session(
            db, session_id, status=SESSION_LOGGED_OUT, reason=REASON_USER_LOGOUT
        )
        if ended is not None and ended.candidate_id == candidate.id:
            await record_session_event(
                db,
                corporate_id=candidate.corporate_id,
                candidate_id=candidate.id,
                event_type=LOGOUT,
                occurred_at=ended.logged_out_at,
                duration_seconds=_session_seconds(ended.logged_in_at, ended.logged_out_at),
                session_id=ended.id,
                request=request,
            )
    clear_device_session(candidate)
    await db.commit()
    return {"ok": True}


def _session_seconds(start, end) -> int | None:
    """Whole seconds between two aware datetimes (never negative)."""
    if start is None or end is None:
        return None
    return max(0, int((end - start).total_seconds()))


@router.get("/dashboard")
async def get_dashboard(
    candidate: Candidate = Depends(get_current_candidate), db: AsyncSession = Depends(get_db)
):
    return await CandidateService.get_dashboard(db, candidate)


@router.get("/test/{assessment_id}", response_model=CandidateTestResponse)
async def get_test(
    assessment_id: UUID,
    candidate: Candidate = Depends(get_current_candidate),
    db: AsyncSession = Depends(get_db),
):
    """Load the runner payload without starting the attempt clock.

    ``started_at`` is null until the candidate explicitly posts ``/start``
    (instruction screen → "I'm ready to begin"). Prefetch from the dashboard
    is therefore safe and will not mark modules ``IN_PROGRESS``.
    """
    try:
        assessment, progress, answers = await CandidateService.load_runner_context(
            db, candidate, assessment_id, include_answers=True
        )
    except (
        AssessmentNotFoundError,
        AssessmentAlreadySubmittedError,
        PackageNotOpenError,
        PackageClosedError,
    ) as exc:
        _raise_integrity(exc)

    started_at = getattr(progress, "started_at", None) if progress else None
    expires_at = getattr(progress, "expires_at", None) if progress else None

    return build_runner_payload(
        assessment_id=assessment.id,
        title=assessment.title,
        description=assessment.description,
        questions=assessment.questions,
        time_limit_minutes=assessment.time_limit_minutes,
        # Same resolver the server deadline uses, so client and server agree on timing.
        duration_seconds=assessment_duration_seconds(assessment),
        timer_mode=getattr(assessment, "timer_mode", None),
        shuffle=bool(getattr(assessment, "shuffle_questions", False)),
        seed=f"{candidate.id}:{assessment.id}",
        answers=answers,
        started_at=started_at,
        expires_at=expires_at,
        module_kind=getattr(assessment, "module_kind", None),
        show_top_disclaimer=bool(getattr(assessment, "show_top_disclaimer", False)),
        top_disclaimer_text=getattr(assessment, "top_disclaimer_text", None),
        show_confidentiality_notice=bool(
            getattr(assessment, "show_confidentiality_notice", False)
        ),
        confidentiality_notice_text=getattr(assessment, "confidentiality_notice_text", None),
    )


@router.post("/test/{assessment_id}/start")
async def start_test(
    assessment_id: UUID,
    request: Request,
    candidate: Candidate = Depends(get_current_candidate),
    db: AsyncSession = Depends(get_db),
):
    """Mark the module ``IN_PROGRESS`` and start the countdown after explicit consent.

    Lightweight path: set ``started_at`` / deadline metadata only. Questions were
    already delivered by ``GET /test`` from the pre-bundled JSONB column — do not
    re-fetch or re-parse the bank here.
    """
    try:
        assessment, progress = await CandidateService.require_writable_assessment(
            db,
            candidate,
            assessment_id,
            for_update=True,
            include_questions=False,
        )
        first_start = progress is None or progress.started_at is None
        # One commit for progress + MODULE_START (no second round-trip).
        progress = await CandidateService.ensure_started(
            db,
            candidate,
            assessment,
            progress,
            commit=False,
        )
        if first_start:
            await record_session_event(
                db,
                corporate_id=candidate.corporate_id,
                candidate_id=candidate.id,
                event_type=MODULE_START,
                assessment_id=assessment.id,
                assessment_name=getattr(assessment, "title", None),
                # Same DB clock as the attempt timer, not the app host clock.
                occurred_at=getattr(progress, "started_at", None),
                request=request,
                commit=False,
            )
        try:
            await db.commit()
        except IntegrityError:
            # Two tabs raced on first start; the other insert won.
            await db.rollback()
            assessment, progress = await CandidateService.require_writable_assessment(
                db,
                candidate,
                assessment_id,
                for_update=True,
                include_questions=False,
            )
            progress = await CandidateService.ensure_started(
                db, candidate, assessment, progress, commit=True
            )
    except (
        AssessmentNotFoundError,
        AssessmentAlreadySubmittedError,
        PackageNotOpenError,
        PackageClosedError,
    ) as exc:
        _raise_integrity(exc)

    # Same DB clock the gate used, so remaining_seconds matches the deadline.
    now = request_clock(db)
    duration = assessment_duration_seconds(assessment)
    expires_at = getattr(progress, "expires_at", None)
    write_at = strict_deadline(
        progress.started_at, duration, expires_at=expires_at
    )
    # Exact-time ARQ finalize at the display deadline (safety sweep covers misses).
    if expires_at is not None:
        await enqueue_finalize_expired_assessment(
            candidate.id,
            progress.assessment_id,
            defer_until=expires_at,
            started_at=progress.started_at,
        )
    return {
        "assessment_id": str(assessment.id),
        "status": progress.status,
        "started_at": progress.started_at,
        "expires_at": expires_at,
        "write_expires_at": write_at,
        "server_now": now,
        "remaining_seconds": remaining_seconds(
            progress.started_at,
            duration,
            now,
            expires_at=expires_at,
        ),
        "write_remaining_seconds": write_remaining_seconds(
            progress.started_at,
            duration,
            now,
            expires_at=expires_at,
        ),
    }


@router.post("/autosave")
async def autosave(
    save_data: ResponseSave,
    candidate: Candidate = Depends(get_current_candidate),
    db: AsyncSession = Depends(get_db),
):
    started = time.perf_counter()
    try:
        # Deadlock victims (e.g. HR reset racing this save) retry server-side.
        resp = await retry_on_deadlock(
            lambda: CandidateService.autosave_response(db, candidate, save_data),
            session=db,
        )
    except AssessmentTimeExpiredError as exc:
        if exc.auto_finalized:
            # Late autosave finalized the module: queue scoring exactly as a
            # normal submit does, or it would stay unscored forever.
            await enqueue_finalize_and_score_ai(
                candidate.id, save_data.assessment_id, await_inline=False
            )
            if exc.package_complete:
                await enqueue_refresh_report_synthesis(
                    candidate.id, await_inline=False
                )
        _raise_integrity(exc)
    except (
        AssessmentNotFoundError,
        AssessmentAlreadySubmittedError,
        AssessmentNotStartedError,
        PackageNotOpenError,
        PackageClosedError,
        UnknownQuestionError,
    ) as exc:
        _raise_integrity(exc)
    duration_ms = (time.perf_counter() - started) * 1000
    logger.debug(
        "autosave_http candidate_id=%s assessment_id=%s duration_ms=%.1f",
        candidate.id,
        save_data.assessment_id,
        duration_ms,
    )
    return {"id": str(resp.id), "saved_at": resp.saved_at}


@router.post("/test/{assessment_id}/submit")
async def submit_test(
    assessment_id: UUID,
    request: Request,
    candidate: Candidate = Depends(get_current_candidate),
    db: AsyncSession = Depends(get_db),
    body: ResponseSubmit | None = None,
):
    try:
        # Single fast transaction: upsert answers, flip COMPLETED, write
        # MODULE_COMPLETE. Scoring / Gemini / PDF stay on the ARQ queue.
        progress, package_complete, company_name, _title = await retry_on_deadlock(
            lambda: CandidateService.submit_test(
                db,
                candidate,
                assessment_id,
                pending_responses=(body.responses if body else None),
                client_duration_seconds=(body.total_module_duration_seconds if body else None),
                record_complete_event=True,
                request=request,
            ),
            session=db,
        )
    except (
        AssessmentNotFoundError,
        AssessmentAlreadySubmittedError,
        AssessmentNotStartedError,
        PackageNotOpenError,
        PackageClosedError,
    ) as exc:
        _raise_integrity(exc)
    await enqueue_finalize_and_score_ai(
        candidate.id, assessment_id, await_inline=False
    )
    # package_complete is completed_count == total_count for this package.
    # Queue narrative synthesis on the worker; do not wait on Gemini here.
    if package_complete:
        await enqueue_refresh_report_synthesis(candidate.id, await_inline=False)
    # Scores stay server-side: echoing them lets candidates calibrate answers
    # across modules or share keyed results.
    return {
        "assessment_id": str(progress.assessment_id),
        "status": progress.status,
        "completed_at": progress.completed_at,
        "package_complete": package_complete,
        "company_name": company_name,
        "jd_scoring_queued": True,
    }
