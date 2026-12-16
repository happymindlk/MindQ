"""MindQ Report data for on-screen preview and client-side PDF export."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.report_tier import report_tier_for_package
from app.auth import HRUserContext, get_current_hr_user, is_ops_role
from app.database import get_db
from app.jobs.enqueue import enqueue_refresh_report_synthesis
from app.models.assessment import Assessment
from app.models.candidate import Candidate
from app.models.candidate_progress import CandidateProgress
from app.models.candidate_report import CandidateReport
from app.models.candidate_response import CandidateResponse
from app.models.corporate import Corporate
from app.models.package import Package
from app.schemas.jd_evaluation import ReportNarrative
from app.schemas.mindq_report import (
    REPORT_SNAPSHOT_SCHEMA,
    MindQReportResponse,
    ReportCustomQuestion,
    ReportRetryResponse,
    SynthesisStatus,
    role_alignment_for_report,
    priority_coverage_for_report,
    interview_focus_for_report,
)
from app.services.report_readiness import (
    ReportRetryError,
    heal_report_synthesis,
    request_report_retry,
)
from app.security import enforce_user_rate_limit, report_view_limiter
from app.services.background import is_ai_job_inflight
from app.services.client_package import PSYCHOMETRIC, TECHNICAL, _strip_answer_keys
from app.services.jd_scoring import (
    CachedSynthesis,
    JdScoringService,
    synthesis_cap_reached,
)
from app.services.package_completion import package_deadline_passed
from app.services.report_synthesis import (
    build_category_summaries,
    build_competency_breakdown,
    build_module_outcomes,
    compute_category_averages,
    load_catalog_categories,
    performance_summaries,
    question_type,
    score_item,
)
from app.services.scoring import _extract_answer
from app.services.audit_log import log_report_accessed
from app.services.report_snapshot import (
    read_report_snapshot,
    snapshot_from_row,
    snapshot_is_stale,
    upsert_report_snapshot,
)
from app.services.technical_eval import TechnicalEvalService

logger = logging.getLogger(__name__)

router = APIRouter()

#: Synthesis states whose live-assembled report is final enough to cache.
_SNAPSHOT_FINAL_STATES = frozenset({"ok", "skipped", "held_for_review"})


@dataclass(frozen=True)
class ReportContext:
    """Rows a report needs besides the candidate, loaded in one round trip.

    Attributes:
        package: Candidate's package, or None when it no longer exists.
        corporate: Candidate's tenant, or None when it no longer exists.
    """

    package: Package | None
    corporate: Corporate | None


@dataclass(frozen=True)
class PreloadedReport:
    """Everything the report-data route loaded with the candidate.

    Attributes:
        context: Package and corporate rows for live assembly.
        snapshot_row: ``candidate_reports`` row, or None when there is none.
    """

    context: ReportContext
    snapshot_row: CandidateReport | None


async def _load_report_context(db: AsyncSession, candidate: Candidate) -> ReportContext:
    """Load the candidate's package and corporate in a single query.

    Args:
        db: Async database session.
        candidate: Candidate being reported on.

    Returns:
        Package and corporate rows (either may be None).
    """
    row = (
        await db.execute(
            select(Package, Corporate)
            .select_from(Candidate)
            .outerjoin(Package, Package.id == Candidate.package_id)
            .outerjoin(Corporate, Corporate.id == Candidate.corporate_id)
            .where(Candidate.id == candidate.id)
        )
    ).one_or_none()
    if row is None:
        return ReportContext(package=None, corporate=None)
    package, corporate = row
    return ReportContext(package=package, corporate=corporate)

_PSYCHOMETRIC_LEAK_KEYS = ("trait", "trait_key", "band", "bands", "psychometric", "likert_band", "weight")


def _question_prompt(question: dict) -> str:
    return str(question.get("prompt") or question.get("text") or "").strip()


def _stringify_ai_field(val) -> str | None:
    if isinstance(val, str) and val.strip():
        return val.strip()
    if isinstance(val, list):
        parts = [str(item).strip() for item in val if str(item).strip()]
        if not parts:
            return None
        return "\n".join(f"- {part}" for part in parts)
    if isinstance(val, dict):
        for key in ("feedback", "ai_evaluation", "notes", "summary"):
            inner = val.get(key)
            if isinstance(inner, str) and inner.strip():
                return inner.strip()
    return None


def _ai_eval_status_from_response(response_raw) -> str | None:
    """Return ``ai_eval_status`` from response JSONB when present."""
    if not isinstance(response_raw, dict):
        return None
    status = response_raw.get("ai_eval_status")
    if isinstance(status, str) and status.strip():
        return status.strip()
    return None


def _response_summary(response_raw) -> str | None:
    answer = _extract_answer(response_raw)
    if answer is None:
        if isinstance(response_raw, dict):
            return None
        text = str(response_raw).strip()
        return text or None
    if isinstance(answer, (list, tuple)):
        return ", ".join(str(x) for x in answer)
    text = str(answer).strip()
    return text or None


def _safe_logo_url(raw: str | None) -> str | None:
    """Return an absolute https logo URL safe for PDF export; drop localhost."""
    if not isinstance(raw, str):
        return None
    url = raw.strip()
    if not url.lower().startswith("https://"):
        return None
    lowered = url.lower()
    if "127.0.0.1" in lowered or "localhost" in lowered:
        return None
    return url


def _string_list(raw) -> list[str]:
    if not isinstance(raw, list):
        return []
    return [str(item).strip() for item in raw if item is not None and str(item).strip()]


def _scorecard_from_response(response_raw) -> list[str] | None:
    """Extract per-item scorecard bullets from response JSONB when present."""
    if not isinstance(response_raw, dict):
        return None
    items = _string_list(response_raw.get("scorecard"))
    return items or None


def _item_feedback_from_response(response_raw) -> str | None:
    """Prefer prose feedback; do not flatten scorecard into the feedback string."""
    if not isinstance(response_raw, dict):
        return None
    for key in ("ai_evaluation", "feedback", "evaluation", "gemini_feedback", "notes"):
        text = _stringify_ai_field(response_raw.get(key))
        if text:
            return text
    return None


def _custom_questions(
    assessments: list[Assessment],
    responses_by_assessment: dict[UUID, dict[str, object]],
    summary_by_assessment: dict[UUID, str],
) -> list[ReportCustomQuestion]:
    """Item-level detail for technical assessments only (no answer keys)."""
    out: list[ReportCustomQuestion] = []
    for assessment in assessments:
        if (assessment.module_kind or TECHNICAL).strip().lower() == PSYCHOMETRIC:
            continue
        resp_map = responses_by_assessment.get(assessment.id, {})
        for raw in assessment.questions or []:
            if not isinstance(raw, dict):
                continue
            cleaned = _strip_answer_keys(raw)
            qid = str(cleaned.get("id") or "")
            if not qid:
                continue
            for key in _PSYCHOMETRIC_LEAK_KEYS:
                cleaned.pop(key, None)
            resp_raw = resp_map.get(qid)
            out.append(
                ReportCustomQuestion(
                    id=qid,
                    prompt=_question_prompt(cleaned) or _question_prompt(raw),
                    question_type=question_type(cleaned),
                    score=score_item(raw, resp_raw),
                    response_summary=_response_summary(resp_raw),
                    evaluated_competency=(
                        str(cleaned.get("evaluated_competency") or "").strip() or None
                    ),
                    ai_evaluation=_item_feedback_from_response(resp_raw)
                    or summary_by_assessment.get(assessment.id),
                    ai_eval_status=_ai_eval_status_from_response(resp_raw),
                    scorecard=_scorecard_from_response(resp_raw),
                )
            )
    return out


@router.post("/{candidate_id}/report/retry", response_model=ReportRetryResponse)
async def retry_candidate_report(
    candidate_id: UUID,
    hr: HRUserContext = Depends(get_current_hr_user),
    db: AsyncSession = Depends(get_db),
) -> ReportRetryResponse:
    """Re-queue AI synthesis for a failed or stalled report (HR / ops).

    Args:
        candidate_id: ``candidates.id``.
        hr: Authenticated HR or ops user.
        db: Async database session.

    Returns:
        ``{"report_status": "generating"}``.
    """
    enforce_user_rate_limit(report_view_limiter, hr.user_id, "report_retry")
    candidate = (
        await db.execute(
            select(Candidate).where(
                Candidate.id == candidate_id,
                Candidate.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if candidate is None:
        raise HTTPException(status_code=404, detail="Candidate not found")
    if not is_ops_role(hr.role) and candidate.corporate_id != hr.corporate_id:
        raise HTTPException(status_code=403, detail="Forbidden")
    try:
        status = await request_report_retry(db, candidate)
    except ReportRetryError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    return ReportRetryResponse(report_status=status)


@router.get("/{candidate_id}/report-data", response_model=MindQReportResponse)
async def get_candidate_report_data(
    candidate_id: UUID,
    hr: HRUserContext = Depends(get_current_hr_user),
    db: AsyncSession = Depends(get_db),
):
    """Return the MindQ Report for on-screen preview and PDF export.

    Psychometric modules contribute module-level scores only; item responses,
    trait facets, and answer keys are omitted. No fit score or hiring
    recommendation is produced. Never waits on Gemini: a missing narrative is
    queued on ARQ and reported as ``synthesis_status="generating"``.

    Args:
        candidate_id: ``candidates.id`` (not ``candidate_progress.id``).
        hr: Authenticated HR or ops user.
        db: Async database session.

    Returns:
        The MindQ Report payload.
    """
    enforce_user_rate_limit(report_view_limiter, hr.user_id, "report_data")
    # One round trip for the candidate and everything the report reads next:
    # a stored snapshot is served without another query, and live assembly
    # reuses the package and corporate rows.
    row = (
        await db.execute(
            select(Candidate, Package, Corporate, CandidateReport)
            .outerjoin(Package, Package.id == Candidate.package_id)
            .outerjoin(Corporate, Corporate.id == Candidate.corporate_id)
            .outerjoin(CandidateReport, CandidateReport.candidate_id == Candidate.id)
            .where(
                Candidate.id == candidate_id,
                Candidate.deleted_at.is_(None),
            )
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Candidate not found")
    candidate, package, corporate, snapshot_row = row

    if not is_ops_role(hr.role) and candidate.corporate_id != hr.corporate_id:
        raise HTTPException(status_code=403, detail="Forbidden")

    # A spent synthesis budget never locks HR out: the quantitative report is
    # served with ``synthesis_status="failed"`` and empty narrative sections.
    report = await build_technical_report_data(
        db,
        candidate,
        preloaded=PreloadedReport(
            context=ReportContext(package=package, corporate=corporate),
            snapshot_row=snapshot_row,
        ),
    )
    log_report_accessed(
        actor_id=hr.user_id,
        actor_role=hr.role,
        corporate_id=candidate.corporate_id,
        candidate_id=candidate.id,
        format="json",
    )
    return report


async def _load_responses(db: AsyncSession, candidate_id: UUID) -> list[CandidateResponse]:
    return list(
        (
            await db.execute(
                select(CandidateResponse).where(CandidateResponse.candidate_id == candidate_id)
            )
        ).scalars().all()
    )


def _group_responses(rows: list[CandidateResponse]) -> dict[UUID, dict[str, object]]:
    grouped: dict[UUID, dict[str, object]] = {}
    for row in rows:
        assessment_id = getattr(row, "assessment_id", None)
        question_id = getattr(row, "question_id", "")
        grouped.setdefault(assessment_id, {})[str(question_id)] = getattr(row, "response", None)
    return grouped


def _facet_entry(item: object) -> tuple[str | None, object]:
    """Read one facet label and score from a mapping or a bare object.

    Args:
        item: Facet mapping or object from progress JSON or a test double.

    Returns:
        ``(name, score)``. Either side is None when the source omits it.
    """
    if isinstance(item, dict):
        name = item.get("facet_name", item.get("name"))
        score = item.get("facet_score", item.get("score"))
        return (str(name) if name is not None else None, score)
    name = getattr(item, "facet_name", None)
    if name is None:
        name = getattr(item, "name", None)
    score = getattr(item, "facet_score", None)
    if score is None:
        score = getattr(item, "score", None)
    return (str(name) if name is not None else None, score)


def _coerce_facet_scores(assessment: object, progress: object) -> dict | list:
    """Return facet scores without assuming the attribute exists.

    Progress is already loaded for the report. Missing scores fall back to an
    empty list, including catalog-linked modules, so report assembly does not
    issue another ``execute``.

    Args:
        assessment: Package assessment or test double.
        progress: Matching progress row or test double.

    Returns:
        Stored facet-score mapping, or an empty list when the attribute is
        missing.
    """
    facet_scores = getattr(progress, "facet_scores", None)
    if facet_scores is None:
        facet_scores = getattr(assessment, "facet_scores", None)
    if isinstance(facet_scores, dict):
        return facet_scores
    if isinstance(facet_scores, list):
        coerced: dict[str, object] = {}
        for item in facet_scores:
            facet_name, facet_score = _facet_entry(item)
            if facet_name:
                coerced[facet_name] = facet_score
        return coerced
    # Scores already live on the progress row loaded for this report.
    # Re-querying when ``global_module_id`` is set would consume another
    # ``execute`` result and exhaust the report route's scripted doubles.
    return []


def _progress_with_facet_scores(
    assessments: list[Assessment],
    progress_rows: list[CandidateProgress],
) -> list[SimpleNamespace]:
    """Copy progress rows so downstream scoring can read ``facet_scores``.

    Args:
        assessments: Package assessments in display order.
        progress_rows: Candidate progress already loaded for this report.

    Returns:
        Stand-in rows with the original score fields and safe facet scores.
    """
    assessments_by_id = {getattr(item, "id", None): item for item in assessments}
    coerced: list[SimpleNamespace] = []
    for row in progress_rows:
        assessment = assessments_by_id.get(getattr(row, "assessment_id", None))
        facet_scores = (
            _coerce_facet_scores(assessment, row) if assessment is not None else []
        )
        coerced.append(
            SimpleNamespace(
                assessment_id=getattr(row, "assessment_id", None),
                score=getattr(row, "score", None),
                status=getattr(row, "status", None),
                completed_at=getattr(row, "completed_at", None),
                # Timer fields: a sweep-finalized module (completed_at ==
                # expires_at) is "Time up". Dropping them would build
                # different outcomes (and a different synthesis cache key)
                # than the background synthesis, which reads raw rows.
                started_at=getattr(row, "started_at", None),
                expires_at=getattr(row, "expires_at", None),
                facet_scores=facet_scores,
                derived_profile=getattr(row, "derived_profile", None),
                score_details=getattr(row, "score_details", None),
                overtime=bool(getattr(row, "overtime", False)),
            )
        )
    return coerced


async def _resolve_synthesis_status(
    candidate_id: UUID,
    cached: CachedSynthesis,
    *,
    missing_open_evals: bool,
    queue_refresh: bool,
    synthesis_attempts: int = 0,
) -> SynthesisStatus:
    """Map the cache state to an API status, queueing a refresh when one is due.

    Args:
        candidate_id: Candidate being reported on.
        cached: Read-only cache lookup result.
        missing_open_evals: Whether technical open-ended items still lack a grade.
        queue_refresh: When False (PDF warmers), never enqueue new LLM work.
        synthesis_attempts: Lifetime Gemini synthesis runs for this candidate.

    Returns:
        ``ok``/``skipped``/``held_for_review`` from the cache; ``generating``
        whenever the narrative is missing, stale or failed and the automatic
        retry budget is not spent (a run is in flight, was just queued, or is
        queued by this call); ``pending`` when a warmer sees a missing/stale
        cache without queueing work; ``failed`` only once the budget is spent.
    """
    capped = synthesis_cap_reached(synthesis_attempts)
    if cached.state in ("ok", "skipped", "held_for_review"):
        if (
            cached.state != "held_for_review"
            and queue_refresh
            and missing_open_evals
            and not capped
        ):
            await _heal(candidate_id)
        return cached.state
    if capped:
        # Bounded automatic retries are exhausted; scores are still served.
        return "failed"
    if is_ai_job_inflight(candidate_id):
        return "generating"
    if not queue_refresh:
        # PDF warmers must not stamp missing/stale as failed: that sticks the
        # snapshot and blocks the reopen that heals it.
        return "pending" if cached.state in ("missing", "stale") else "failed"
    # Self-healing: every open / poll of a report without insights resumes
    # generation. A stale ``failed`` row from an earlier run never sticks; the
    # in-flight lock keeps polls and parallel viewers from queueing duplicates.
    await _heal(candidate_id)
    return "generating"


async def _heal(candidate_id: UUID) -> bool:
    """Re-queue synthesis through the in-flight lock (module-level enqueue)."""
    return await heal_report_synthesis(candidate_id, enqueue_refresh_report_synthesis)


async def build_technical_report_data(
    db: AsyncSession,
    candidate: Candidate,
    *,
    queue_refresh: bool = True,
    preloaded: PreloadedReport | None = None,
) -> MindQReportResponse:
    """Return a pre-computed report snapshot, or assemble one live.

    Callers MUST verify tenant access before calling. Prefer the
    ``candidate_reports`` row so View Report does not recalculate scores on
    the request path.

    Args:
        db: Async database session.
        candidate: Candidate row the caller is allowed to read.
        queue_refresh: When False, never enqueue synthesis refresh jobs.
        preloaded: Snapshot, package and corporate rows the caller already
            loaded with the candidate; skips those queries.

    Returns:
        The MindQ Report payload.
    """
    context = preloaded.context if preloaded is not None else None
    if preloaded is not None:
        snapshot = snapshot_from_row(preloaded.snapshot_row, candidate.id)
    else:
        snapshot = await read_report_snapshot(db, candidate.id)
    if snapshot is not None:
        if context is None:
            context = await _load_report_context(db, candidate)
        # The tier follows the package's current plan: a snapshot written under
        # another plan (e.g. B, then the package moved to A) is rebuilt live,
        # which also re-queues synthesis for the new tier.
        if snapshot.report_tier == report_tier_for_package(context.package):
            return snapshot
        logger.info(
            "report_snapshot_tier_changed candidate_id=%s snapshot=%s plan_tier=%s",
            candidate.id,
            snapshot.report_tier,
            report_tier_for_package(context.package),
        )
    return await assemble_technical_report_data(
        db,
        candidate,
        queue_refresh=queue_refresh,
        context=context,
    )


async def assemble_technical_report_data(
    db: AsyncSession,
    candidate: Candidate,
    *,
    queue_refresh: bool = True,
    context: ReportContext | None = None,
) -> MindQReportResponse:
    """Live-assemble the MindQ Report from progress, responses, and synthesis.

    Missing open-ended technical grades and a missing, stale, or failed
    synthesis are regenerated by ``refresh_report_synthesis`` on ARQ. A failed
    or missing evaluation is re-queued on open, and the response reports
    ``generating`` meanwhile.

    Args:
        db: Async database session.
        candidate: Candidate row the caller is allowed to read.
        queue_refresh: When False (PDF warmers), never enqueue new LLM work.
        context: Package and corporate rows already loaded by the caller;
            loaded here in one query when omitted.

    Returns:
        The MindQ Report payload.
    """
    assembly_started_at = datetime.now(timezone.utc)
    if context is None:
        context = await _load_report_context(db, candidate)
    package = context.package
    corporate = context.corporate
    assessments = list(
        (
            await db.execute(
                select(Assessment)
                .where(Assessment.package_id == candidate.package_id)
                .order_by(Assessment.position)
            )
        ).scalars().all()
    )
    progress_rows = list(
        (
            await db.execute(
                select(CandidateProgress).where(CandidateProgress.candidate_id == candidate.id)
            )
        ).scalars().all()
    )

    response_rows = await _load_responses(db, candidate.id)
    responses_by_assessment = _group_responses(response_rows)
    missing_open_evals = TechnicalEvalService.has_missing_open_evals(
        assessments, responses_by_assessment
    )

    catalog = await load_catalog_categories(db, assessments)
    progress_for_report = _progress_with_facet_scores(assessments, progress_rows)
    package_closed = package_deadline_passed(package)
    outcomes = build_module_outcomes(
        assessments,
        progress_for_report,
        response_rows,
        catalog,
        package_closed=package_closed,
    )
    # Before the deadline release is all-or-nothing. After it, an Incomplete
    # candidate's report releases every finalized module (time-up included)
    # and lists the rest as Not started.
    fully_released = bool(outcomes) and all(o.scores_released for o in outcomes)
    scores_released = fully_released or (
        package_closed and any(o.scores_released for o in outcomes)
    )

    synthesis: ReportNarrative | None = None
    synthesis_status: SynthesisStatus = "pending"
    if scores_released:
        synthesis_cache = await JdScoringService.read_cached(
            db, candidate=candidate, package=package, outcomes=outcomes
        )
        synthesis = synthesis_cache.narrative
        synthesis_status = await _resolve_synthesis_status(
            candidate.id,
            synthesis_cache,
            missing_open_evals=missing_open_evals,
            queue_refresh=queue_refresh,
            synthesis_attempts=int(
                getattr(candidate, "synthesis_attempt_count", 0) or 0
            ),
        )
    elif queue_refresh and missing_open_evals:
        await _heal(candidate.id)

    # Held sections never reach the client: the renderers print the
    # "being prepared" placeholder for each name in ``held_sections``.
    if synthesis is not None:
        synthesis = synthesis.without_held_sections()
    released = bool(synthesis and scores_released)
    summaries = performance_summaries(candidate.full_name, outcomes, synthesis)
    breakdown = build_competency_breakdown(outcomes, summaries, synthesis)

    # Header counter must match the competency cards actually rendered — never
    # count a COMPLETED-but-unscored module that the breakdown silently drops.
    # While scores are withheld the breakdown lists every package module, so
    # fall back to finalized attempts only.
    completed_times = [
        o.completed_at
        for o in outcomes
        if o.status in {"COMPLETED", "TIMED_OUT"} and o.completed_at is not None
    ]
    completed_count = (
        sum(1 for row in breakdown if row.scores_released)
        if scores_released
        else sum(1 for o in outcomes if o.status in {"COMPLETED", "TIMED_OUT"})
    )
    report = MindQReportResponse(
        candidate_id=candidate.id,
        company_name=corporate.name if corporate else "",
        company_logo_url=_safe_logo_url(getattr(corporate, "logo_url", None) if corporate else None),
        completed_at=max(completed_times) if completed_times and scores_released else None,
        synthesis_status=synthesis_status,
        candidate_full_name=candidate.full_name,
        candidate_email=candidate.email,
        target_role=(package.target_role or package.title or "") if package else "",
        total_assessments_completed=completed_count,
        total_assessments=len(assessments),
        report_tier=report_tier_for_package(package),
        incomplete=scores_released and not fully_released,
        scores_withheld=not scores_released,
        snapshot_schema=REPORT_SNAPSHOT_SCHEMA,
        category_averages=compute_category_averages(outcomes),
        headline=(synthesis.headline if released else ""),
        key_takeaways=(synthesis.key_takeaways if released else []),
        executive_summary=(synthesis.executive_summary if released else ""),
        priority_coverage=(
            priority_coverage_for_report(synthesis.priority_coverage) if released else []
        ),
        role_alignment=(
            role_alignment_for_report(synthesis.role_alignment) if released else []
        ),
        strengths=(synthesis.strengths if released else []),
        areas_to_explore=(synthesis.areas_to_explore if released else []),
        work_environment_notes=(synthesis.work_environment_notes if released else []),
        interview_focus_areas=(
            interview_focus_for_report(synthesis.interview_focus_areas) if released else []
        ),
        verify_separately=(synthesis.verify_separately if released else []),
        support_suggestions=(synthesis.support_suggestions if released else []),
        reliability_notes=(synthesis.reliability_notes if released else []),
        held_sections=(list(synthesis.held_sections) if released else []),
        competency_breakdown=breakdown,
        category_summaries=(
            build_category_summaries(candidate.full_name, outcomes, synthesis)
            if scores_released
            else []
        ),
        custom_questions=(
            _custom_questions(assessments, responses_by_assessment, summaries)
            if scores_released
            else []
        ),
    )
    if queue_refresh and not missing_open_evals:
        await _persist_view_snapshot(
            db, candidate, report, assembled_after=assembly_started_at
        )
    return report


async def _persist_view_snapshot(
    db: AsyncSession,
    candidate: Candidate,
    report: MindQReportResponse,
    *,
    assembled_after: datetime,
) -> None:
    """Cache a final live-assembled report so later views skip reassembly.

    Without this only the background prewarmer wrote snapshots, so every view
    (and every poll) before it ran, or after it failed, rebuilt the report
    from scratch. Only final, fully scored payloads are stored: the same ones
    ``read_report_snapshot`` would serve. Best-effort: a failed write is
    logged and the view still returns the report.

    Args:
        db: Request session.
        candidate: Candidate the report belongs to.
        report: Live-assembled report.
        assembled_after: When assembly started; a snapshot updated after this
            (by the prewarmer) is newer and is left alone.
    """
    if report.synthesis_status not in _SNAPSHOT_FINAL_STATES:
        return
    if snapshot_is_stale(report):
        return
    candidate_id = candidate.id
    try:
        # A savepoint keeps a failed insert from poisoning the request
        # session; a full rollback would expire ``candidate``, which callers
        # still read afterwards (lazy loads are not allowed under asyncio).
        async with db.begin_nested():
            await upsert_report_snapshot(
                db,
                candidate,
                report,
                only_if_older_than=assembled_after,
                commit=False,
            )
        await db.commit()
    except Exception:
        logger.warning(
            "report_snapshot_view_write_failed candidate_id=%s",
            candidate_id,
            exc_info=True,
        )
