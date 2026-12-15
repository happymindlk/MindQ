"""Ops corporate package history and the "share package" email workflow."""
from __future__ import annotations

import logging
from uuid import UUID

from app.services.report_tier import normalize_report_plan
from app.jobs.enqueue import enqueue_package_share
from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.assessment import Assessment
from app.models.candidate import Candidate
from app.models.candidate_progress import CandidateProgress
from app.models.corporate import Corporate
from app.models.package import Package
from app.schemas.client_package import (
    CorporatePackageItem,
    PackageDisplayStatus,
    SharePackageResponse,
)
from app.services.email import (
    candidate_portal_link,
    format_package_label,
    hr_portal_login_link,
    render_package_share_html,
)

from app.services.email import redact_access_code, redact_link

logger = logging.getLogger(__name__)


class PackageShareError(Exception):
    """Share request cannot be fulfilled; ``code`` identifies the reason.

    Codes: ``not_published``, ``no_recipient``.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def display_status(package: Package) -> PackageDisplayStatus:
    """Collapse ``status`` + ``is_active`` into the ops-facing lifecycle label.

    Args:
        package: Loaded package row.

    Returns:
        ``draft`` while editing (drafts are created with ``is_active=False``),
        ``archived`` when a published suite is soft-deleted, else ``published``.
    """
    status = (package.status or "").lower()
    if status == "draft":
        return "draft"
    if package.is_active is False:
        return "archived"
    if status == "published":
        return "published"
    return "draft"


async def list_corporate_packages(
    session: AsyncSession,
    corporate_id: UUID,
    *,
    origin: str | None = None,
) -> list[CorporatePackageItem]:
    """List a corporate's packages with invited / completed candidate counts.

    A candidate counts as completed once their COMPLETED progress rows cover every
    assessment in the package (matching the admin UI's ``candidateStatus``).

    Args:
        session: Async database session.
        corporate_id: Target corporate UUID.
        origin: Absolute frontend origin for share links.

    Returns:
        Packages newest first.

    Raises:
        LookupError: No corporate exists with ``corporate_id``.
    """
    exists = (
        await session.execute(select(Corporate.id).where(Corporate.id == corporate_id))
    ).scalar_one_or_none()
    if exists is None:
        raise LookupError("Corporate not found")

    # Scope both aggregates to this tenant before grouping. Postgres cannot push
    # the outer join predicate into a GROUP BY subquery, so unscoped versions
    # aggregated every tenant's assessments and progress rows on each call.
    tenant_candidate_packages = select(Candidate.package_id).where(
        Candidate.corporate_id == corporate_id
    )
    tenant_candidates = select(Candidate.id).where(Candidate.corporate_id == corporate_id)
    assessment_totals = (
        select(Assessment.package_id, func.count(Assessment.id).label("total"))
        .where(Assessment.package_id.in_(tenant_candidate_packages))
        .group_by(Assessment.package_id)
        .subquery()
    )
    completed_per_candidate = (
        select(CandidateProgress.candidate_id, func.count(CandidateProgress.id).label("done"))
        .where(
            CandidateProgress.status == "COMPLETED",
            CandidateProgress.candidate_id.in_(tenant_candidates),
        )
        .group_by(CandidateProgress.candidate_id)
        .subquery()
    )
    total = func.coalesce(assessment_totals.c.total, 0)
    done = func.coalesce(completed_per_candidate.c.done, 0)
    candidate_stats = (
        select(
            Candidate.package_id,
            func.count(Candidate.id).label("invited"),
            func.sum(case((and_(total > 0, done >= total), 1), else_=0)).label("completed"),
        )
        .outerjoin(
            completed_per_candidate,
            completed_per_candidate.c.candidate_id == Candidate.id,
        )
        .outerjoin(assessment_totals, assessment_totals.c.package_id == Candidate.package_id)
        .where(
            Candidate.corporate_id == corporate_id,
            Candidate.deleted_at.is_(None),
        )
        .group_by(Candidate.package_id)
        .subquery()
    )

    # Soft-deleted published suites stay in DB for history but leave the company grid.
    # Drafts keep ``is_active=False`` until publish, so keep them via status == draft.
    rows = (
        await session.execute(
            select(
                Package,
                func.coalesce(candidate_stats.c.invited, 0),
                func.coalesce(candidate_stats.c.completed, 0),
            )
            .outerjoin(candidate_stats, candidate_stats.c.package_id == Package.id)
            .where(
                Package.corporate_id == corporate_id,
                (Package.status == "draft") | (Package.is_active.is_(True)),
            )
            .order_by(Package.created_at.desc())
        )
    ).all()

    hr_link = hr_portal_login_link(origin=origin)
    items: list[CorporatePackageItem] = []
    for package, invited, completed in rows:
        status = display_status(package)
        published = status == "published"
        items.append(
            CorporatePackageItem(
                id=package.id,
                title=package.title,
                target_role=package.target_role,
                report_plan=normalize_report_plan(getattr(package, "report_plan", None)),
                status=status,
                access_code=package.access_code,
                invited_count=int(invited or 0),
                completed_count=int(completed or 0),
                published_at=package.published_at,
                created_at=package.created_at,
                open_time=package.open_time,
                close_time=package.close_time,
                candidate_link=(
                    candidate_portal_link(package.access_code, origin=origin) if published else None
                ),
                hr_login_link=hr_link if published else None,
            )
        )
    return items


async def share_package(
    session: AsyncSession,
    package_id: UUID,
    recipient_email: str | None,
    *,
    origin: str | None = None,
) -> SharePackageResponse:
    """Queue candidate + HR access email for a published package and open enrollment.

    SES delivery runs on the ARQ worker so the HTTP response returns immediately.
    Open enrollment is enabled when the share is accepted, not gated on SMTP
    round-trip success.

    Args:
        session: Async database session.
        package_id: Target package UUID.
        recipient_email: Normalized override; None falls back to the corporate HR email.
        origin: Absolute frontend origin for links in the email and response.

    Returns:
        Delivery acknowledgement plus the links that were queued.

    Raises:
        LookupError: The package does not exist.
        PackageShareError: Not published or no recipient.
    """
    row = (
        await session.execute(
            select(Package, Corporate)
            .join(Corporate, Corporate.id == Package.corporate_id)
            .where(Package.id == package_id)
        )
    ).first()
    if row is None:
        raise LookupError("Package not found")
    package, corporate = row

    if display_status(package) != "published":
        raise PackageShareError(
            "not_published", "Only published, active packages can be shared."
        )

    recipient = recipient_email or (corporate.contact_email or "").strip().lower() or None
    if not recipient:
        raise PackageShareError(
            "no_recipient",
            "No recipient email and the corporate has no HR contact email.",
        )

    html_content = render_package_share_html(
        corporate_name=corporate.name,
        package_title=package.title,
        access_code=package.access_code,
        origin=origin,
    )
    subject = f"Assessment access: {format_package_label(package.title)}"
    candidate_link = candidate_portal_link(package.access_code, origin=origin)
    logger.info(
        "[INVITE DISPATCHED] Candidate=%s Code=%s Link=%s",
        recipient,
        redact_access_code(package.access_code),
        redact_link(candidate_link),
    )
    # Open enrollment before SES so a delivery failure cannot undo accept.
    if not package.allow_open_enrollment:
        package.allow_open_enrollment = True
        await session.commit()
    await enqueue_package_share(
        package_id=package_id,
        recipient=recipient,
        subject=subject,
        html_content=html_content,
    )
    logger.info("Package share queued package=%s to=%s", package_id, recipient)

    return SharePackageResponse(
        success=True,
        sent_to=recipient,
        candidate_link=candidate_portal_link(package.access_code, origin=origin),
        access_code=package.access_code,
        hr_login_link=hr_portal_login_link(origin=origin),
    )
