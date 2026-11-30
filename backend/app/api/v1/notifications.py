from datetime import datetime, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession
from app.database import get_db, retry_on_deadlock
from app.auth import get_current_hr_user, HRUserContext, is_ops_role
from starlette.concurrency import run_in_threadpool
from app.jobs.enqueue import enqueue_nudge_email, enqueue_purge_candidate_report_files
from app.schemas.session_log import (
    CandidateSessionItem,
    CandidateSessionListResponse,
    CandidateSessionLogItem,
    CandidateSessionLogListResponse,
)
from app.models.candidate_session import REASON_ADMIN_RESET, SESSION_REVOKED
from app.services.candidate_service import CandidateService
from app.services.candidate_sessions import (
    SESSION_LIST_MAX_LIMIT,
    close_all_for_candidate,
    list_sessions_for_candidate,
)
from app.services.package_service import PackageService
from app.services.session_log import SESSION_LOG_MAX_LIMIT, list_session_logs_for_candidate
from app.services import storage as storage_service
from app.security import email_limiter, enforce_user_rate_limit

router = APIRouter()


@router.get("/{candidate_id}/session-logs", response_model=CandidateSessionLogListResponse)
async def get_candidate_session_logs(
    candidate_id: UUID,
    hr: HRUserContext = Depends(get_current_hr_user),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(500, ge=1, le=SESSION_LOG_MAX_LIMIT),
    offset: int = Query(0, ge=0),
):
    """Return chronological login / device / module timing audit rows.

    Ops may read any tenant; HR is limited to their own corporate.

    Args:
        candidate_id: ``candidates.id``.
        hr: Authenticated HR or ops user.
        db: Async database session.

    Returns:
        Ordered session log items for the candidate.
    """
    candidate = await CandidateService.get_candidate(db, candidate_id)
    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found")
    if not is_ops_role(hr.role) and candidate.corporate_id != hr.corporate_id:
        raise HTTPException(status_code=404, detail="Candidate not found")

    rows = await list_session_logs_for_candidate(db, candidate_id, limit=limit, offset=offset)
    return CandidateSessionLogListResponse(
        items=[CandidateSessionLogItem.model_validate(row) for row in rows]
    )


@router.get("/{candidate_id}/sessions", response_model=CandidateSessionListResponse)
async def get_candidate_sessions(
    candidate_id: UUID,
    hr: HRUserContext = Depends(get_current_hr_user),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(100, ge=1, le=SESSION_LIST_MAX_LIMIT),
    offset: int = Query(0, ge=0),
):
    """Return newest-first portal sessions (login / last seen / logout, device).

    Ops may read any tenant; HR is limited to their own corporate.

    Args:
        candidate_id: ``candidates.id``.
        hr: Authenticated HR or ops user.
        db: Async database session.
        limit: Page size.
        offset: Rows to skip.

    Returns:
        Session items with UTC timestamps and parsed device telemetry.
    """
    candidate = await CandidateService.get_candidate(db, candidate_id)
    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found")
    if not is_ops_role(hr.role) and candidate.corporate_id != hr.corporate_id:
        raise HTTPException(status_code=404, detail="Candidate not found")

    rows = await list_sessions_for_candidate(db, candidate_id, limit=limit, offset=offset)
    return CandidateSessionListResponse(
        items=[CandidateSessionItem.model_validate(row) for row in rows]
    )


@router.post("/{id}/nudge")
async def nudge_candidate(
    id: UUID,
    hr: HRUserContext = Depends(get_current_hr_user),
    db: AsyncSession = Depends(get_db),
):
    """Queue a reminder email to a candidate. HR-only, tenant-scoped."""
    enforce_user_rate_limit(email_limiter, hr.user_id, "candidate_nudge")
    candidate = await CandidateService.get_candidate(db, id)
    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found")
    # service_role bypasses RLS, so enforce tenant isolation in code.
    if candidate.corporate_id != hr.corporate_id:
        raise HTTPException(status_code=403, detail="Forbidden")

    package = await PackageService.get_package(db, candidate.package_id)
    # Prefer package PIN so nudge links match Client Portal / invite emails.
    nudge_code = package.access_code if package else candidate.access_code
    await enqueue_nudge_email(
        candidate.email,
        candidate.full_name,
        nudge_code,
        package.title if package else "your assessment",
        candidate_id=candidate.id,
    )
    return {"sent": True, "queued": True, "candidate_id": str(candidate.id)}


@router.post("/{id}/reset")
async def reset_candidate_assessment(
    id: UUID,
    hr: HRUserContext = Depends(get_current_hr_user),
    db: AsyncSession = Depends(get_db),
):
    """Clear a candidate's assessment progress so they can retake from scratch.

    Ops may reset any tenant; HR is limited to their own corporate.

    Args:
        id: ``candidates.id``.
        hr: Authenticated HR or ops user.
        db: Async database session.

    Returns:
        Success payload confirming the assessment was reset.
    """
    candidate = await CandidateService.get_candidate(db, id)
    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found")

    # service_role bypasses RLS, so enforce tenant isolation in code.
    # Ops manages every client company; HR stays in their own tenant.
    if not is_ops_role(hr.role) and candidate.corporate_id != hr.corporate_id:
        raise HTTPException(status_code=403, detail="Forbidden")

    await retry_on_deadlock(
        lambda: CandidateService.reset_assessment(db, candidate), session=db
    )
    # A reset is the HR escape hatch for the strict single-device lock: end
    # every live portal session (their tokens now get 401 "Session ended").
    await close_all_for_candidate(
        db, candidate.id, status=SESSION_REVOKED, reason=REASON_ADMIN_RESET
    )
    candidate.active_device_id = None
    await db.commit()
    # boto3 is synchronous: run it in a worker thread so a slow bucket
    # cannot stall every candidate autosave on this worker (P1-11).
    await run_in_threadpool(
        storage_service.purge_cached_reports, candidate.corporate_id, candidate.id
    )
    # Marker so clients can invalidate local drafts / caches after an admin reset.
    reset_at = datetime.now(timezone.utc).isoformat()
    return {
        "success": True,
        "message": "Candidate assessment successfully reset",
        "reset_at": reset_at,
        "status": "NOT_STARTED",
        "started_at": None,
    }


@router.post("/{id}/soft-delete")
async def soft_delete_candidate(
    id: UUID,
    hr: HRUserContext = Depends(get_current_hr_user),
    db: AsyncSession = Depends(get_db),
):
    """Soft-delete a candidate so they leave active lists and exports.

    Ops-only. Historical rows (responses, progress, evaluations) remain in
    PostgreSQL with ``deleted_at`` set.

    Args:
        id: ``candidates.id``.
        hr: Authenticated user (must be ops).
        db: Async database session.

    Returns:
        Success payload confirming the candidate was soft-deleted.
    """
    if not is_ops_role(hr.role):
        raise HTTPException(status_code=403, detail="Forbidden")

    candidate = await CandidateService.get_candidate(db, id)
    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found")

    await CandidateService.soft_delete_candidate(
        db, candidate, admin_user_id=hr.user_id
    )
    return {
        "success": True,
        "message": "Candidate successfully deleted",
    }


@router.delete("/{id}", status_code=204)
async def erase_candidate(
    id: UUID,
    hr: HRUserContext = Depends(get_current_hr_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Hard-delete a candidate (right to erasure), including stored reports.

    Ops may erase any tenant; HR is limited to their own corporate. Cross-tenant
    HR probes and missing ids both return 404 so existence is not leaked.

    Args:
        id: ``candidates.id``.
        hr: Authenticated HR or ops user.
        db: Async database session.

    Returns:
        Empty 204 response on success.
    """
    candidate = await CandidateService.get_candidate(db, id)
    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found")

    if not is_ops_role(hr.role) and candidate.corporate_id != hr.corporate_id:
        # Collapse forbidden cross-tenant probes to 404 (do not confirm existence).
        raise HTTPException(status_code=404, detail="Candidate not found")

    corporate_id, candidate_id = await CandidateService.erase_candidate(
        db, candidate, admin_user_id=hr.user_id
    )
    # DB rows are already gone; the PDFs are deleted by a retrying job so a
    # transient storage error cannot leave them behind (P1-16).
    await enqueue_purge_candidate_report_files(corporate_id, candidate_id)
    return Response(status_code=204)
