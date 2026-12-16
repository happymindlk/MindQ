"""HTTP response schema for the MindQ Report (preview, PDF, bulk export)."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, computed_field

from app.schemas.jd_evaluation import (
    ALIGNMENT_LABELS,
    Alignment,
    CapabilityKey,
    Confidence,
    Importance,
)
from app.services.report_tier import ReportTier

ReportCategory = Literal["Cognitive", "Personality", "Behavioral", "Technical"]
# ``pending``: package not finished, so scores are withheld and no narrative is due.
# ``generating``: scores are final and a background job is writing the narrative;
# clients should poll.
SynthesisStatus = Literal[
    "ok", "failed", "skipped", "pending", "generating", "held_for_review"
]
# Client-facing readiness: ``ready`` only once deterministic scores and the AI
# synthesis (competency breakdown prose, strengths / areas to explore) exist.
ReportStatus = Literal["generating", "ready", "failed"]

# Bump when report assembly changes so stored ``candidate_reports`` snapshots
# rebuild live. v2: fully answered auto-submits are no longer "Timed Out".
# v3: prompt v6 (report tier, priority coverage, structured interview items,
# held sections). v4: stored narratives get the v6 follow-up corrections on
# read (interview order, "Look for" strip, alignment labels, rule fallbacks).
REPORT_SNAPSHOT_SCHEMA = 4

_READY_SYNTHESIS: frozenset[str] = frozenset({"ok", "skipped", "held_for_review"})


def report_status_from_synthesis(status: str | None) -> ReportStatus:
    """Map a ``SynthesisStatus`` onto the client-facing ``ReportStatus``.

    Args:
        status: Synthesis status from the report payload or snapshot row.

    Returns:
        ``ready`` for ok / skipped / held_for_review, ``failed`` for failed,
        otherwise ``generating`` (pending / generating / unknown).
    """
    if status in _READY_SYNTHESIS:
        return "ready"
    if status == "failed":
        return "failed"
    return "generating"


class SubscaleScore(BaseModel):
    """One trait or facet shown under a module that must not be blended."""

    name: str
    mean: float | None = None
    sum: float | None = None
    position_pct: float | None = None
    band: str | None = None
    band_label: str | None = None


class ReportSubscaleNote(BaseModel):
    """Gemini note for one subscale, exposed on the report breakdown."""

    subscale_key: str
    note: str


class AssessmentBreakdownItem(BaseModel):
    """One package assessment in the competency breakdown.

    Numerical fields stay null until the candidate's entire package is
    ``COMPLETED`` (``scores_released=False``), or, after the package deadline,
    per finalized module. Timed-out modules still render with a ``TIMED_OUT``
    status and an explicit incomplete band; never-started modules after the
    deadline carry ``status="NOT_STARTED"`` and ``status_note="Not started"``.
    """

    category: ReportCategory
    assessment_name: str
    score: float | None = Field(default=None, ge=0, le=100)
    display_score: str | None = None
    band: str | None = None
    score_kind: str | None = None
    subscales: list[SubscaleScore] = Field(default_factory=list)
    # Concise sentence on performance; null while scores are withheld.
    performance_summary: str | None = None
    role_relevance: str | None = None
    subscale_notes: list[ReportSubscaleNote] = Field(default_factory=list)
    status: str | None = None
    scores_released: bool = True
    timed_out: bool = False
    # Explains timed-out / partial submissions under the competency card.
    status_note: str | None = None


PsychometricCategory = Literal["Cognitive", "Personality", "Behavioral"]


class CategorySummaryItem(BaseModel):
    """Holistic prose summary for one psychometric pillar (Technical excluded)."""

    category: PsychometricCategory
    summary: str


class RoleAlignmentReportItem(BaseModel):
    """One capability row in the role-alignment table."""

    capability_key: CapabilityKey
    capability_label: str
    importance: Importance
    alignment: Alignment
    alignment_label: str
    confidence: Confidence
    evidence: str


class PriorityCoverageReportItem(BaseModel):
    """Whether a completed assessment informs one job priority (v6, both tiers)."""

    capability_key: CapabilityKey
    capability_label: str
    importance: Importance
    assessed: bool


class InterviewFocusReportItem(BaseModel):
    """One concrete interview focus area (v6)."""

    topic: str
    linked_to: str
    why: str
    questions: list[str] = Field(default_factory=list)
    listen_for: str


class ReportCustomQuestion(BaseModel):
    """Sanitized technical item evaluation (no answer keys)."""

    id: str
    prompt: str
    question_type: str
    score: float | None = None
    response_summary: str | None = None
    evaluated_competency: str | None = None
    ai_evaluation: str | None = None
    # Discriminator from response JSONB: ``ok`` | ``failed`` (legacy ``unavailable``).
    ai_eval_status: str | None = None
    scorecard: list[str] | None = None


class MindQReport(BaseModel):
    """Core MindQ Report content (synthesis v6 narrative + scored modules).

    ``category_averages`` is always null (Scoring Spec v2 forbids unlike-test
    pillar averages). Clients hide the dashboard cards when this is empty.
    """

    candidate_full_name: str
    candidate_email: str
    target_role: str
    total_assessments_completed: int = Field(ge=0)
    # ``essentials`` (Plan A) or ``full`` (Plans B and C), from the package plan.
    report_tier: ReportTier = "full"
    category_averages: dict[ReportCategory, float] | None = None
    headline: str = ""
    key_takeaways: list[str] = Field(default_factory=list)
    executive_summary: str
    priority_coverage: list[PriorityCoverageReportItem] = Field(default_factory=list)
    role_alignment: list[RoleAlignmentReportItem] = Field(default_factory=list)
    strengths: list[str] = Field(default_factory=list)
    areas_to_explore: list[str] = Field(default_factory=list)
    work_environment_notes: list[str] = Field(default_factory=list)
    interview_focus_areas: list[InterviewFocusReportItem] = Field(default_factory=list)
    verify_separately: list[str] = Field(default_factory=list)
    support_suggestions: list[str] = Field(default_factory=list)
    reliability_notes: list[str] = Field(default_factory=list)
    competency_breakdown: list[AssessmentBreakdownItem] = Field(default_factory=list)
    category_summaries: list[CategorySummaryItem] = Field(default_factory=list)
    # Sections held for MindQ review (content withheld); renderers print the
    # "being prepared" placeholder in their place.
    held_sections: list[str] = Field(default_factory=list)


class MindQReportResponse(MindQReport):
    """MindQ Report plus branding and item-level technical detail for rendering."""

    candidate_id: UUID
    company_name: str
    # Absolute https logo only (localhost filtered out for PDF safety).
    company_logo_url: str | None = None
    completed_at: datetime | None = None
    # Lets the UI tell "synthesis failed" apart from "not yet run".
    synthesis_status: SynthesisStatus = "pending"
    custom_questions: list[ReportCustomQuestion] = Field(default_factory=list)
    # Modules in the package; with ``total_assessments_completed`` renders
    # "X / Y" in the report header after the deadline.
    total_assessments: int = 0
    # Deadline passed with some modules never finalized; scores are released
    # per finalized module and the rest are marked Not started.
    incomplete: bool = False
    # Before the deadline with modules still unfinished, every score is masked.
    # Renderers show status-only rows and "X / Y" instead of an empty report.
    scores_withheld: bool = False
    # Payloads stored before a field existed parse as schema 1 (stale).
    snapshot_schema: int = 1

    @computed_field  # type: ignore[prop-decorator]
    @property
    def report_status(self) -> ReportStatus:
        """``generating`` | ``ready`` | ``failed``, derived from ``synthesis_status``."""
        return report_status_from_synthesis(self.synthesis_status)


class ReportRetryResponse(BaseModel):
    """Result of an HR Retry on a failed / stalled report."""

    report_status: ReportStatus


class SynthesisResetResponse(BaseModel):
    """Result of an ops reset of a candidate's report-synthesis budget."""

    synthesis_attempt_count: int
    requeued: bool = Field(
        description="True when this call queued a fresh synthesis run.",
    )


def role_alignment_for_report(items: list[Any] | None) -> list[RoleAlignmentReportItem]:
    """Map Gemini role_alignment rows onto the HTTP report shape.

    Args:
        items: ``ReportNarrative.role_alignment`` rows (or None).

    Returns:
        Rows with display ``alignment_label`` filled from ``ALIGNMENT_LABELS``.
    """
    out: list[RoleAlignmentReportItem] = []
    for item in items or []:
        if hasattr(item, "model_dump"):
            data = item.model_dump()
        elif isinstance(item, dict):
            data = item
        else:
            continue
        alignment = data.get("alignment")
        out.append(
            RoleAlignmentReportItem(
                capability_key=data["capability_key"],
                capability_label=data["capability_label"],
                importance=data["importance"],
                alignment=alignment,
                alignment_label=ALIGNMENT_LABELS.get(alignment, str(alignment or "")),
                confidence=data["confidence"],
                evidence=data["evidence"],
            )
        )
    return out


def priority_coverage_for_report(items: list[Any] | None) -> list[PriorityCoverageReportItem]:
    """Map Gemini priority_coverage rows onto the HTTP report shape.

    Args:
        items: ``ReportNarrative.priority_coverage`` rows (or None).

    Returns:
        Valid rows only; anything that is not a coverage object is dropped.
    """
    out: list[PriorityCoverageReportItem] = []
    for item in items or []:
        data = item.model_dump() if hasattr(item, "model_dump") else item
        if not isinstance(data, dict):
            continue
        try:
            out.append(PriorityCoverageReportItem.model_validate(data))
        except ValueError:
            continue
    return out


def interview_focus_for_report(items: list[Any] | None) -> list[InterviewFocusReportItem]:
    """Map Gemini interview focus items onto the HTTP report shape.

    Plain strings (the pre-v6 shape) are dropped, so a stale payload can never
    render as a v6 interview card.

    Args:
        items: ``ReportNarrative.interview_focus_areas`` rows (or None).

    Returns:
        Structured items with at least a topic and one question.
    """
    out: list[InterviewFocusReportItem] = []
    for item in items or []:
        data = item.model_dump() if hasattr(item, "model_dump") else item
        if not isinstance(data, dict):
            continue
        try:
            parsed = InterviewFocusReportItem.model_validate(data)
        except ValueError:
            continue
        if parsed.topic.strip() and any(q.strip() for q in parsed.questions):
            out.append(parsed)
    return out
