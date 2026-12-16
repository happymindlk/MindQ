"""Ops admin company + single-package endpoints."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID

from starlette.concurrency import run_in_threadpool
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from sqlalchemy import select, text, update
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import HRUserContext, get_current_ops_user
from app.database import get_db
from app.exceptions import schema_drift_detail
from app.models.candidate import Candidate
from app.models.corporate import Corporate
from app.schemas.client_package import (
    AdminCandidateOverviewRow,
    AdminCandidateScorecard,
    AdminCorporateBrandingUpdate,
    AdminCorporateRow,
    AdminPackageOverviewRow,
    AdminPackageDetail,
    AdminPackageUpdateRequest,
    CandidateModuleProgress,
    CompanyCreateRequest,
    CompanyCreateResponse,
    CompanyLogoResponse,
    CompanyUpdateRequest,
    HrInviteRequest,
    HrInviteResponse,
    PackageDeleteResponse,
    PackageScheduleResponse,
    PackageScheduleUpdate,
)
from app.schemas.mindq_report import SynthesisResetResponse
from app.services.package_completion import (
    build_module_progress,
    deadline_passed,
    load_candidate_modules,
    report_eligible,
)
from app.services.client_package import (
    ClientPackageError,
    ClientPackageService,
    PackageLockedError,
    pipeline_status,
)
from app.models.hr_user import HRUser
from app.services.hr_membership import (
    OPS_ROLES,
    find_ops_role_for_email,
    hr_display_name,
    upsert_hr_membership,
)
from app.services.storage import (
    LogoStorageError,
    LogoValidationError,
    upload_logo,
    validate_logo_upload,
)
from app.services.report_readiness import heal_report_synthesis
from app.services.supabase_admin import SupabaseAdminError, invite_hr_user_by_email

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post("/companies", response_model=CompanyCreateResponse)
async def create_company(
    body: CompanyCreateRequest,
    db: AsyncSession = Depends(get_db),
    _: HRUserContext = Depends(get_current_ops_user),
):
    """Insert a corporates row. Slug is generated from name when omitted.

    Args:
        body: Company name and optional slug.
        db: Async database session.
        _: Authenticated ops user.

    Returns:
        Inserted company id, name, slug, and created_at.
    """
    try:
        return await ClientPackageService.create_company(db, body)
    except ClientPackageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/companies/{company_id}", response_model=CompanyCreateResponse)
async def update_company(
    company_id: UUID,
    body: CompanyUpdateRequest,
    db: AsyncSession = Depends(get_db),
    _: HRUserContext = Depends(get_current_ops_user),
):
    """Edit a company's display name or HR contact email.

    Ops writes go through the service role because ``corporates_update_own``
    RLS only lets HR users update their own tenant.

    Args:
        company_id: Target corporate UUID.
        body: Fields to change; omitted fields are left untouched.
        db: Async database session.
        _: Authenticated ops user.

    Returns:
        The updated company.
    """
    try:
        return await ClientPackageService.update_company(db, company_id, body)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ClientPackageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/companies/{company_id}", response_model=CompanyCreateResponse)
async def delete_company(
    company_id: UUID,
    db: AsyncSession = Depends(get_db),
    _: HRUserContext = Depends(get_current_ops_user),
):
    """Soft-delete a company: hide it from active views, keep its records.

    Args:
        company_id: Target corporate UUID.
        db: Async database session.
        _: Authenticated ops user.

    Returns:
        The company with ``is_active`` set to False.
    """
    try:
        return await ClientPackageService.soft_delete_company(db, company_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/companies/{company_id}/logo", response_model=CompanyLogoResponse)
async def upload_company_logo(
    company_id: UUID,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    _: HRUserContext = Depends(get_current_ops_user),
):
    """Upload a logo for any company to Supabase Storage and persist ``corporates.logo_url``.

    Args:
        company_id: Target corporate UUID.
        file: PNG, JPEG, or WebP image up to 2 MB.
        db: Async database session.
        _: Authenticated ops user.

    Returns:
        The persisted public logo URL.
    """
    exists = (
        await db.execute(
            select(Corporate.id).where(
                Corporate.id == company_id, Corporate.is_active.is_(True)
            )
        )
    ).scalar_one_or_none()
    if exists is None:
        raise HTTPException(status_code=404, detail="Company not found")

    raw = await file.read()
    try:
        filename, content_type = validate_logo_upload(
            file.content_type, raw, file.filename, corporate_id=company_id
        )
    except LogoValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        public_url = await run_in_threadpool(
            upload_logo, company_id, filename, raw, content_type
        )
    except LogoStorageError as exc:
        logger.error("Logo upload failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    try:
        company = await ClientPackageService.set_company_logo(db, company_id, public_url)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return CompanyLogoResponse(logo_url=company.logo_url or public_url)


@router.post(
    "/companies/{company_id}/invite-hr",
    response_model=HrInviteResponse,
)
async def invite_hr(
    company_id: UUID,
    body: HrInviteRequest,
    db: AsyncSession = Depends(get_db),
    _: HRUserContext = Depends(get_current_ops_user),
):
    """Invite an HR user via Supabase Auth Admin and map them to the company.

    Uses the service role key to call ``invite_user_by_email``, then upserts
    ``public.hr_users`` with ``role='hr'`` and stamps ``corporates.contact_email``.
    Emails already mapped to an ops role (admin/owner) are rejected with 409 so
    an invite can never demote an internal operator.

    Args:
        company_id: Target corporate UUID.
        body: Work email to invite.
        db: Async database session.
        _: Authenticated ops user.

    Returns:
        Success acknowledgement with the invited email.
    """
    corporate = (
        await db.execute(
            select(Corporate).where(
                Corporate.id == company_id, Corporate.is_active.is_(True)
            )
        )
    ).scalar_one_or_none()
    if not corporate:
        raise HTTPException(status_code=404, detail="Company not found")

    if await find_ops_role_for_email(db, body.email):
        raise HTTPException(
            status_code=409,
            detail="This email belongs to an internal operator and cannot be invited as HR.",
        )

    from app.services.email import resolve_frontend_origin

    redirect_to = f"{resolve_frontend_origin()}/client/dashboard"
    try:
        user_id = invite_hr_user_by_email(body.email, redirect_to=redirect_to)
    except SupabaseAdminError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    # One HR user maps to exactly one company. Re-inviting an email that is
    # already bound elsewhere must not silently move them (the old upsert
    # overwrote corporate_id, so HR landed in the wrong portal).
    existing = (
        await db.execute(select(HRUser).where(HRUser.user_id == user_id))
    ).scalar_one_or_none()
    if (
        existing is not None
        and existing.corporate_id != company_id
        and existing.role not in OPS_ROLES
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                "This email already has HR access to another company. "
                "Remove them there before inviting them here."
            ),
        )

    await upsert_hr_membership(
        db,
        user_id=user_id,
        corporate_id=company_id,
        full_name=hr_display_name(body.email),
    )
    if not corporate.contact_email:
        corporate.contact_email = body.email
    # Persist a fully normalized whitelist so OTP lookup is case-stable.
    normalized = [
        entry.strip().lower()
        for entry in (corporate.allowed_hr_emails or [])
        if entry and str(entry).strip()
    ]
    if body.email not in normalized:
        normalized.append(body.email)
    corporate.allowed_hr_emails = normalized
    await db.commit()

    return HrInviteResponse(
        success=True,
        message="Access link sent",
        email=body.email,
    )


_CANDIDATE_OVERVIEW_COLUMNS = """
    o.id, o.corporate_id, o.package_id, o.full_name, o.email, o.access_code,
    o.logged_in_at, o.created_at, o.package_title, o.total_assessments,
    o.completed_assessments, o.technical_score, o.avg_score, o.evaluated,
    o.completed_at,
    pk.close_time as package_close_time,
    now() as db_now,
    exists (
        select 1
          from public.candidate_progress p
         where p.candidate_id = o.id
           and p.status = 'IN_PROGRESS'
           and p.expires_at > now()
    ) as has_running_timer
"""

# One round trip: overview + package deadline + running-timer flag. The
# exists() probe hits the partial index on expires_at (status = IN_PROGRESS).
_CANDIDATE_OVERVIEW_SQL = f"""
    select {_CANDIDATE_OVERVIEW_COLUMNS}
      from public.candidate_overview o
      join public.packages pk on pk.id = o.package_id
     where (cast(:package_id as uuid) is null or o.package_id = cast(:package_id as uuid))
     order by o.created_at desc, o.id desc
     limit :limit offset :offset
"""

#: Page size for the unfiltered (all-tenant) candidate list when none is given.
UNFILTERED_CANDIDATES_DEFAULT_LIMIT = 500
#: Upper bound for any explicit ``limit`` on ``GET /admin/candidates``.
CANDIDATES_MAX_LIMIT = 2000

# One round trip for the whole scorecard. The candidate's package scopes the
# assessments; child rows come back as jsonb arrays (decoded by the driver).
# ``evaluation_found`` tells "no evaluation" apart from a row with a NULL payload.
_SCORECARD_SQL = f"""
    select {_CANDIDATE_OVERVIEW_COLUMNS},
           ev.found as evaluation_found,
           ev.payload as evaluation_payload,
           ev.status as evaluation_status,
           ev.generated_at as evaluation_generated_at,
           coalesce((
               select jsonb_agg(jsonb_build_object(
                          'id', a.id, 'title', a.title,
                          'position', a.position, 'questions', a.questions
                      ) order by a.position)
                 from public.assessments a
                where a.package_id = o.package_id
           ), '[]'::jsonb) as scorecard_assessments,
           coalesce((
               select jsonb_agg(jsonb_build_object(
                          'assessment_id', r.assessment_id,
                          'question_id', r.question_id,
                          'response', r.response
                      ))
                 from public.candidate_responses r
                where r.candidate_id = o.id
           ), '[]'::jsonb) as scorecard_responses,
           coalesce((
               select jsonb_agg(jsonb_build_object(
                          'assessment_id', p.assessment_id, 'status', p.status,
                          'score', p.score, 'completed_at', p.completed_at,
                          'expires_at', p.expires_at, 'overtime', p.overtime
                      ))
                 from public.candidate_progress p
                where p.candidate_id = o.id
           ), '[]'::jsonb) as scorecard_progress
      from public.candidate_overview o
      join public.packages pk on pk.id = o.package_id
      left join lateral (
          select true as found, e.payload, e.status, e.generated_at
            from public.candidate_evaluations e
           where e.candidate_id = o.id
           order by e.generated_at desc nulls last
           limit 1
      ) ev on true
     where o.id = cast(:candidate_id as uuid)
"""

_SCORECARD_EXTRA_KEYS = (
    "evaluation_found",
    "evaluation_payload",
    "evaluation_status",
    "evaluation_generated_at",
    "scorecard_assessments",
    "scorecard_responses",
    "scorecard_progress",
)


def _json_timestamp(value: object) -> datetime | None:
    """Parse a timestamptz that went through ``jsonb`` (ISO 8601 text).

    jsonb renders it in the session time zone; normalize to UTC to match what
    the driver returns for a plain timestamptz column.
    """
    if value is None:
        return None
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return parsed.astimezone(timezone.utc)


def _json_uuid(value: object) -> UUID:
    """Parse a uuid that went through ``jsonb`` (text)."""
    return value if isinstance(value, UUID) else UUID(str(value))


_COMPLETION_HELPER_KEYS = ("package_close_time", "db_now", "has_running_timer")


def _with_completion(row: dict, *, modules: list[dict] | None = None) -> dict:
    """Attach the deadline-aware status and report flag to an overview row.

    The row carries ``package_close_time``, ``db_now`` and
    ``has_running_timer`` from ``_CANDIDATE_OVERVIEW_COLUMNS``; they are
    consumed here and not returned.

    Args:
        row: Overview row as a dict.
        modules: Optional per-module progress dicts (scorecard only).

    Returns:
        The row with ``pipeline_status``, ``deadline_passed``,
        ``report_available`` and ``assessments`` set.
    """
    out = {k: v for k, v in row.items() if k not in _COMPLETION_HELPER_KEYS}
    closed = deadline_passed(row.get("package_close_time"), row.get("db_now"))
    completed = int(row.get("completed_assessments") or 0)
    status = pipeline_status(
        completed=completed,
        total=int(row.get("total_assessments") or 0),
        logged_in=bool(row.get("logged_in_at")),
        evaluated=bool(row.get("evaluated")),
        deadline_passed=closed,
        has_running_timer=bool(row.get("has_running_timer")),
    )
    return {
        **out,
        "pipeline_status": status,
        "deadline_passed": closed,
        "report_available": report_eligible(status, completed),
        "assessments": modules or [],
    }


@router.get("/candidates", response_model=list[AdminCandidateOverviewRow])
async def list_admin_candidates(
    package_id: UUID | None = Query(None),
    limit: int | None = Query(None, ge=1, le=CANDIDATES_MAX_LIMIT),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    _: HRUserContext = Depends(get_current_ops_user),
):
    """List ``candidate_overview`` rows across tenants for Assessment History.

    The ops console has no PostgREST grant on ``candidate_progress`` (the
    view is ``security_invoker``), so this read runs server-side behind the
    ops JWT instead of loosening RLS. A single query returns the overview,
    package deadline and running-timer flag, so the deadline-aware status
    (``Incomplete``) and ``report_available`` cost no extra round trips.
    Per-module progress is lazy-loaded via ``/candidates/{id}/modules``.

    A package-filtered list is complete unless ``limit`` is passed. The
    unfiltered list spans every tenant, so it is paged: the newest
    ``UNFILTERED_CANDIDATES_DEFAULT_LIMIT`` rows unless ``limit`` says
    otherwise (both capped at ``CANDIDATES_MAX_LIMIT``).

    Args:
        package_id: Optional package filter.
        limit: Optional page size.
        offset: Rows to skip, newest first.
        db: Async database session.
        _: Authenticated ops user.

    Returns:
        Overview rows, newest first.
    """
    if limit is None and package_id is None:
        limit = UNFILTERED_CANDIDATES_DEFAULT_LIMIT
    try:
        result = await db.execute(
            text(_CANDIDATE_OVERVIEW_SQL),
            {
                "package_id": str(package_id) if package_id else None,
                # LIMIT NULL is no limit in Postgres.
                "limit": limit,
                "offset": offset,
            },
        )
    except ProgrammingError as exc:
        raise HTTPException(status_code=503, detail=schema_drift_detail(exc)) from exc
    return [_with_completion(dict(row)) for row in result.mappings().all()]


@router.get(
    "/candidates/{candidate_id}/modules",
    response_model=list[CandidateModuleProgress],
)
async def list_admin_candidate_modules(
    candidate_id: UUID,
    db: AsyncSession = Depends(get_db),
    _: HRUserContext = Depends(get_current_ops_user),
):
    """Per-module status and ``answered / total`` questions for one candidate.

    One round trip (``load_candidate_modules``); loaded on demand when ops
    expand "Details" in Assessment History.

    Args:
        candidate_id: Target candidate UUID.
        db: Async database session.
        _: Authenticated ops user.

    Returns:
        Modules in package order (empty for unknown candidates).
    """
    try:
        modules = await load_candidate_modules(db, candidate_id)
    except ProgrammingError as exc:
        raise HTTPException(status_code=503, detail=schema_drift_detail(exc)) from exc
    return [m.as_dict() for m in modules]


@router.post(
    "/candidates/{candidate_id}/synthesis/reset",
    response_model=SynthesisResetResponse,
)
async def reset_candidate_synthesis(
    candidate_id: UUID,
    db: AsyncSession = Depends(get_db),
    ops: HRUserContext = Depends(get_current_ops_user),
) -> SynthesisResetResponse:
    """Reset a candidate's report-synthesis budget and re-queue synthesis.

    Escape hatch for a candidate whose narrative used up
    ``MAX_CANDIDATE_SYNTHESIS_ATTEMPTS`` (e.g. during a provider outage).
    Ops-only. The re-queue goes through the usual in-flight lock, so calling
    this twice never starts two runs.

    Args:
        candidate_id: Target candidate UUID.
        db: Async database session.
        ops: Authenticated ops user.

    Returns:
        The new attempt count (0) and whether a synthesis run was queued.

    Raises:
        HTTPException: 404 when the candidate does not exist or was deleted.
    """
    reset = (
        await db.execute(
            update(Candidate)
            .where(Candidate.id == candidate_id, Candidate.deleted_at.is_(None))
            .values(synthesis_attempt_count=0)
            .returning(Candidate.id)
        )
    ).scalar_one_or_none()
    if reset is None:
        raise HTTPException(status_code=404, detail="Candidate not found")
    await db.commit()
    logger.info(
        "report_synthesis_attempts_reset candidate_id=%s actor_id=%s",
        candidate_id,
        ops.user_id,
        extra={"event": "report_synthesis_attempts_reset"},
    )
    requeued = await heal_report_synthesis(candidate_id)
    return SynthesisResetResponse(synthesis_attempt_count=0, requeued=requeued)


@router.get("/candidates/{candidate_id}/scorecard", response_model=AdminCandidateScorecard)
async def get_admin_candidate_scorecard(
    candidate_id: UUID,
    db: AsyncSession = Depends(get_db),
    _: HRUserContext = Depends(get_current_ops_user),
):
    """Return one candidate's overview, evaluation, questions, answers and progress.

    Same server-side read pattern as :func:`list_admin_candidates`: the ops
    console cannot read ``candidate_progress`` / ``candidate_responses``
    through PostgREST, so these reads run behind the ops JWT. Everything
    comes back in one statement (``_SCORECARD_SQL``).

    Args:
        candidate_id: Target candidate UUID.
        db: Async database session.
        _: Authenticated ops user.

    Returns:
        Candidate overview row plus evaluation, assessments, responses, progress.
    """
    try:
        row = (
            await db.execute(
                text(_SCORECARD_SQL), {"candidate_id": str(candidate_id)}
            )
        ).mappings().first()
    except ProgrammingError as exc:
        raise HTTPException(status_code=503, detail=schema_drift_detail(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="Candidate not found")

    evaluation = (
        {
            "payload": row["evaluation_payload"],
            "status": row["evaluation_status"],
            "generated_at": row["evaluation_generated_at"],
        }
        if row["evaluation_found"]
        else None
    )
    assessments = [
        {**a, "id": _json_uuid(a["id"])} for a in row["scorecard_assessments"] or []
    ]
    responses = [
        {**r, "assessment_id": _json_uuid(r["assessment_id"])}
        for r in row["scorecard_responses"] or []
    ]
    progress = [
        {
            **p,
            "assessment_id": _json_uuid(p["assessment_id"]),
            "completed_at": _json_timestamp(p.get("completed_at")),
            "expires_at": _json_timestamp(p.get("expires_at")),
        }
        for p in row["scorecard_progress"] or []
    ]
    candidate_row = {k: v for k, v in row.items() if k not in _SCORECARD_EXTRA_KEYS}
    close_time = candidate_row.get("package_close_time")
    answered: dict[tuple, int] = {}
    for r in responses:
        if r.get("response") is not None:
            key = (candidate_row["id"], r["assessment_id"])
            answered[key] = answered.get(key, 0) + 1
    progress_rows = [
        SimpleNamespace(candidate_id=candidate_row["id"], **dict(p)) for p in progress
    ]
    index = build_module_progress(
        candidate_package={candidate_row["id"]: candidate_row["package_id"]},
        assessments=[
            SimpleNamespace(
                id=a["id"],
                package_id=candidate_row["package_id"],
                title=a.get("title"),
                position=a.get("position"),
                total_questions=len(a.get("questions") or []),
            )
            for a in assessments
        ],
        progress_rows=progress_rows,
        answered=answered,
        close_times={candidate_row["package_id"]: close_time},
        now=candidate_row.get("db_now"),
    )
    modules = index.for_candidate(candidate_row["id"])
    module_by_id = {m.assessment_id: m for m in modules}
    progress_out = []
    for p in progress:
        out = dict(p)
        module = module_by_id.get(out["assessment_id"])
        out.pop("expires_at", None)
        out.pop("overtime", None)
        if module is not None:
            out["display_status"] = module.status
            out["answered_questions"] = module.answered_questions
            out["total_questions"] = module.total_questions
        progress_out.append(out)

    return {
        "candidate": _with_completion(
            candidate_row, modules=[m.as_dict() for m in modules]
        ),
        "evaluation": evaluation,
        "assessments": assessments,
        "responses": responses,
        "progress": progress_out,
    }


# Explicit columns instead of ``select *``: the list never shows the JD text
# (``description``, often several KB per package) and must not ship the
# per-package secrets (``track_secret``, ``review_token``) to every console load.
_PACKAGE_OVERVIEW_SQL = """
    select id, corporate_id, title, target_role, report_plan, status, access_code,
           is_active, allow_open_enrollment, client_approved, published_at,
           reviewed_at, open_time, close_time, created_at, updated_at,
           corporate_name, corporate_slug, candidate_count
      from public.package_overview
     order by created_at desc
"""


@router.get("/packages", response_model=list[AdminPackageOverviewRow])
async def list_admin_packages(
    db: AsyncSession = Depends(get_db),
    _: HRUserContext = Depends(get_current_ops_user),
):
    """List ``package_overview`` rows across tenants (newest first).

    Same server-side pattern as :func:`list_admin_candidates`; replaces the
    console's direct PostgREST read of the view.

    Args:
        db: Async database session.
        _: Authenticated ops user.

    Returns:
        Package rows with corporate name/slug and candidate count.
    """
    try:
        result = await db.execute(text(_PACKAGE_OVERVIEW_SQL))
    except ProgrammingError as exc:
        raise HTTPException(status_code=503, detail=schema_drift_detail(exc)) from exc
    return [dict(row) for row in result.mappings().all()]


async def _load_corporate(db: AsyncSession, corporate_id: UUID) -> Corporate:
    corporate = (
        await db.execute(select(Corporate).where(Corporate.id == corporate_id))
    ).scalar_one_or_none()
    if corporate is None:
        raise HTTPException(status_code=404, detail="Company not found")
    return corporate


@router.get("/corporates/{corporate_id}", response_model=AdminCorporateRow)
async def get_admin_corporate(
    corporate_id: UUID,
    db: AsyncSession = Depends(get_db),
    _: HRUserContext = Depends(get_current_ops_user),
):
    """Return one ``corporates`` row for the branding page.

    Args:
        corporate_id: Target corporate UUID.
        db: Async database session.
        _: Authenticated ops user.

    Returns:
        The full corporate row.
    """
    return await _load_corporate(db, corporate_id)


@router.patch("/corporates/{corporate_id}", response_model=AdminCorporateRow)
async def update_admin_corporate(
    corporate_id: UUID,
    body: AdminCorporateBrandingUpdate,
    db: AsyncSession = Depends(get_db),
    _: HRUserContext = Depends(get_current_ops_user),
):
    """Update branding/contact fields on a corporate.

    Only fields present in the request body change; ``null`` or blank clears.

    Args:
        corporate_id: Target corporate UUID.
        body: Logo URL, brand color, contact email/phone.
        db: Async database session.
        _: Authenticated ops user.

    Returns:
        The updated corporate row.
    """
    corporate = await _load_corporate(db, corporate_id)
    for field in body.model_fields_set:
        setattr(corporate, field, getattr(body, field))
    await db.commit()
    await db.refresh(corporate)
    return corporate


@router.get("/packages/{package_id}", response_model=AdminPackageDetail)
async def get_admin_package(
    package_id: UUID,
    db: AsyncSession = Depends(get_db),
    _: HRUserContext = Depends(get_current_ops_user),
):
    """Return one package with module associations and custom questions.

    Args:
        package_id: Client package UUID.
        db: Async database session.
        _: Authenticated ops user.

    Returns:
        Package metadata, package_modules, and custom_technical_questions.
    """
    try:
        return await ClientPackageService.get_admin_package(db, package_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/packages/{package_id}", response_model=PackageDeleteResponse)
async def delete_admin_package(
    package_id: UUID,
    db: AsyncSession = Depends(get_db),
    _: HRUserContext = Depends(get_current_ops_user),
):
    """Soft-archive a published suite or hard-delete an unpublished draft.

    Published packages set ``is_active=False`` so candidate records remain.
    Drafts are removed entirely. Archived packages leave the company package grid.

    Args:
        package_id: Client package UUID.
        db: Async database session.
        _: Authenticated ops user.

    Returns:
        ``archived`` or ``deleted`` outcome with the package id.
    """
    try:
        return await ClientPackageService.soft_delete_package(db, package_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.put("/packages/{package_id}", response_model=AdminPackageDetail)
async def update_admin_package(
    package_id: UUID,
    body: AdminPackageUpdateRequest,
    db: AsyncSession = Depends(get_db),
    _: HRUserContext = Depends(get_current_ops_user),
):
    """Replace draft package metadata, modules, and custom questions.

    Published packages return HTTP 409 and are not mutated.

    Args:
        package_id: Client package UUID.
        body: Title, optional role/threshold/company, module ids, questions.
        db: Async database session.
        _: Authenticated ops user.

    Returns:
        Updated package detail after the transactional sync.
    """
    try:
        return await ClientPackageService.update_admin_package(db, package_id, body)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PackageLockedError as exc:
        raise HTTPException(
            status_code=409,
            detail="Package is published and locked",
        ) from exc
    except ClientPackageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProgrammingError as exc:
        raise HTTPException(status_code=503, detail=schema_drift_detail(exc)) from exc


@router.patch("/packages/{package_id}/schedule", response_model=PackageScheduleResponse)
async def update_package_schedule(
    package_id: UUID,
    body: PackageScheduleUpdate,
    db: AsyncSession = Depends(get_db),
    _: HRUserContext = Depends(get_current_ops_user),
):
    """Extend (or clear) a package deadline; works on published packages.

    Args:
        package_id: Client package UUID.
        body: New timezone-aware ``close_time`` or null for no deadline.
        db: Async database session.
        _: Authenticated ops user.

    Returns:
        The package's open/close window after the update.
    """
    try:
        return await ClientPackageService.update_schedule(db, package_id, body)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ClientPackageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProgrammingError as exc:
        raise HTTPException(status_code=503, detail=schema_drift_detail(exc)) from exc

