"""Scheduled maintenance jobs (invoke via cron / Task Scheduler against this API)."""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import HRUserContext, get_current_hr_user, get_current_ops_user
from app.config import settings
from app.database import get_db
from app.models.candidate import Candidate
from app.models.package import Package
from app.services.assessment_expiry import ensure_expired_assessments_finalized
from app.services.email_service import EmailService
from app.services.progress_summary import (
    ProgressSummary,
    assessment_counts,
    progress_summaries,
)
from app.security import enforce_user_rate_limit, report_limiter

router = APIRouter()


@router.post("/finalize-expired")
async def finalize_expired_assessments_job(
    _: HRUserContext = Depends(get_current_ops_user),
):
    """Complete timed attempts past their server deadline (ops / admin dashboards).

    Idempotent: safe to call before reading ``candidate_overview`` so expired
    modules appear as Completed without requiring the candidate to reopen.

    Returns:
        Count of assessments newly transitioned to ``COMPLETED``.
    """
    finalized = await ensure_expired_assessments_finalized()
    return {"finalized": finalized}


@router.post("/nudge-due")
async def nudge_candidates_due(
    hr: HRUserContext = Depends(get_current_hr_user),
    db: AsyncSession = Depends(get_db),
):

    """Nudge incomplete candidates whose package is older than NUDGE_AFTER_HOURS.

    Intended to be called by an external scheduler (T-24h). Scoped to the
    caller's corporate. Returns counts only — never candidate PII.
    """
    # Bulk mailer: a handful of runs per window is plenty for a scheduler.
    enforce_user_rate_limit(report_limiter, f"nudge_due:{hr.corporate_id}", "nudge_due")
    cutoff = datetime.now(timezone.utc) - timedelta(hours=settings.NUDGE_AFTER_HOURS)
    packages = (
        await db.execute(
            select(Package).where(
                Package.corporate_id == hr.corporate_id,
                Package.is_active.is_(True),
                Package.created_at <= cutoff,
            )
        )
    ).scalars().all()

    nudged = 0
    skipped = 0
    package_ids = [p.id for p in packages]
    totals = await assessment_counts(db, package_ids)
    # One candidate query + one progress query for every package (was N+1).
    all_candidates = (
        (
            await db.execute(
                select(Candidate).where(
                    Candidate.package_id.in_(package_ids),
                    Candidate.deleted_at.is_(None),
                )
            )
        ).scalars().all()
        if package_ids
        else []
    )
    by_package: dict = {}
    for cand in all_candidates:
        by_package.setdefault(cand.package_id, []).append(cand)
    summaries = await progress_summaries(db, [c.id for c in all_candidates])
    for pkg in packages:
        total = totals.get(pkg.id, 0)
        for cand in by_package.get(pkg.id, []):
            completed = summaries.get(cand.id, ProgressSummary()).completed
            if total > 0 and completed >= total:
                skipped += 1
                continue
            ok = await EmailService.send_nudge_email(
                cand.email, cand.full_name, pkg.access_code, pkg.title
            )
            if ok:
                nudged += 1
            else:
                skipped += 1

    return {
        "nudged": nudged,
        "skipped": skipped,
        "packages_considered": len(packages),
        "after_hours": settings.NUDGE_AFTER_HOURS,
    }
