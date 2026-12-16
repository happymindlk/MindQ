"""Gemini structured output for the MindQ Report synthesis (prompt v6). Isolated from HTTP schemas.

Gemini writes prose only. Scores, categories, and averages are computed
server-side and never round-trip through the model, so a hallucinated number
can never reach a report.
"""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

_SENTENCE_END = (".", "!", "?")
# Lightweight article cleanup for Gemini slips like "a inclination".
_ARTICLE_A_BEFORE_VOWEL = re.compile(r"\ba ([aeiouAEIOU]\w+)\b")
# "Listen for:" is printed by code, so a leading "Look for" repeats it.
_LOOK_FOR_PREFIX = re.compile(r"^look\s+for\s*:?\s+(?=\S)", re.IGNORECASE)
_NOT_ASSESSED = "not assessed"

Alignment = Literal[
    "results_strongly_align",
    "results_partly_align",
    "results_show_less_alignment",
    "not_assessed",
]
Confidence = Literal["high", "moderate", "low"]
Importance = Literal["critical", "important", "helpful"]
Category = Literal["Cognitive", "Personality", "Behavioral"]
# Alias kept for callers that still import the older name.
PsychometricCategory = Category
CapabilityKey = Literal[
    "cap_analytical",
    "cap_judgment",
    "cap_initiative",
    "cap_collaboration",
    "cap_influence",
    "cap_relationships",
    "cap_organisation",
    "cap_composure",
    "cap_curiosity",
    "cap_integrity",
]

ALIGNMENT_LABELS: dict[Alignment, str] = {
    "results_strongly_align": "Results strongly align",
    "results_partly_align": "Results partly align",
    "results_show_less_alignment": "Results show less alignment",
    "not_assessed": "Not assessed",
}

# Display labels from the v6 CAPABILITIES table (code-printed, never Gemini's).
CAPABILITY_LABELS: dict[str, str] = {
    "cap_analytical": "Analytical thinking and problem solving",
    "cap_judgment": "Sound workplace judgement",
    "cap_initiative": "Initiative and ownership",
    "cap_collaboration": "Teamwork and cooperation",
    "cap_influence": "Leading and influencing",
    "cap_relationships": "Building relationships and communicating",
    "cap_organisation": "Organisation and dependability",
    "cap_composure": "Composure under pressure and change",
    "cap_curiosity": "Curiosity and creative thinking",
    "cap_integrity": "Integrity and fairness",
}

# Instruments whose results inform each capability (v6 CAPABILITIES table,
# primary and supporting together). A capability counts as assessed only when
# one of these is present in assessment_scores.
CAPABILITY_SOURCES: dict[str, frozenset[str]] = {
    "cap_analytical": frozenset({"cognicheck", "crt"}),
    "cap_judgment": frozenset({"sjt", "crt", "mini_ipip"}),
    "cap_initiative": frozenset({"personal_initiative", "mini_ipip"}),
    "cap_collaboration": frozenset({"ipip_ipc", "mini_ipip", "sjt"}),
    "cap_influence": frozenset({"ipip_ipc", "mini_ipip", "sjt"}),
    "cap_relationships": frozenset({"ipip_ipc", "mini_ipip"}),
    "cap_organisation": frozenset({"mini_ipip", "sjt"}),
    "cap_composure": frozenset({"mini_ipip", "sjt"}),
    "cap_curiosity": frozenset({"mini_ipip", "personal_initiative"}),
    "cap_integrity": frozenset({"hexaco_hh", "sjt"}),
}

CAPABILITY_KEYS: frozenset[str] = frozenset(
    {
        "cap_analytical",
        "cap_judgment",
        "cap_initiative",
        "cap_collaboration",
        "cap_influence",
        "cap_relationships",
        "cap_organisation",
        "cap_composure",
        "cap_curiosity",
        "cap_integrity",
    }
)


def fix_indefinite_articles(text: str) -> str:
    """Correct ``a`` → ``an`` before vowel-initial words.

    Args:
        text: Prose that may contain article mismatches from the LLM.

    Returns:
        Text with lightweight article corrections applied.
    """
    return _ARTICLE_A_BEFORE_VOWEL.sub(r"an \1", text)


def first_sentence(text: str) -> str:
    """Collapse model prose to exactly one sentence.

    Args:
        text: Raw model text.

    Returns:
        The first sentence, whitespace-normalized and terminated with a period
        when the model omitted punctuation. Empty input returns "".
    """
    cleaned = fix_indefinite_articles(" ".join(str(text or "").split()))
    if not cleaned:
        return ""
    for index, char in enumerate(cleaned):
        if char not in _SENTENCE_END:
            continue
        following = cleaned[index + 1 : index + 3]
        # "3.5" and "e.g. the" are not boundaries; ". The" / ". 80%" are.
        if following == "":
            return cleaned[: index + 1]
        if following[0] == " " and len(following) == 2 and (
            following[1].isupper() or following[1].isdigit()
        ):
            return cleaned[: index + 1]
    return cleaned if cleaned.endswith(_SENTENCE_END) else f"{cleaned}."


def _clean_text(value: Any) -> str:
    return fix_indefinite_articles(" ".join(str(value or "").split()))


def _clean_bullet_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [
        fix_indefinite_articles(" ".join(str(item).split()))
        for item in value
        if str(item or "").strip()
    ]


class SubscaleNote(BaseModel):
    """One Gemini note for a trait or facet under an assessment."""

    subscale_key: str
    note: str = Field(description="One sentence, plain language, tied to the job.")


class CompetencyBreakdownItem(BaseModel):
    """Gemini's narrative for one completed assessment."""

    assessment_key: str = Field(min_length=1)
    assessment_name: str
    performance_summary: str = Field(
        min_length=1, description="One sentence, no line breaks or lists."
    )
    role_relevance: str = Field(
        min_length=1, description="One sentence linking the result to this job."
    )
    subscale_notes: list[SubscaleNote] = Field(default_factory=list)

    @field_validator("performance_summary", mode="after")
    @classmethod
    def enforce_single_sentence(cls, value: str) -> str:
        sentence = first_sentence(value)
        if not sentence:
            raise ValueError("performance_summary must contain a sentence")
        return sentence

    @field_validator("role_relevance", mode="after")
    @classmethod
    def normalize_role_relevance(cls, value: str) -> str:
        cleaned = fix_indefinite_articles(" ".join(str(value or "").split()))
        if not cleaned:
            raise ValueError("role_relevance must not be blank")
        return cleaned


# Back-compat name used by older tests / imports during migration.
AssessmentNarrative = CompetencyBreakdownItem


class CategorySummary(BaseModel):
    """Gemini's holistic summary for one psychometric pillar.

    Technical is excluded: it is reported separately and never carries a
    pillar summary. Prose only — the category average shown beside it is
    computed server-side.
    """

    category: Category
    summary: str = Field(min_length=1, description="2-3 sentences.")

    @field_validator("summary", mode="after")
    @classmethod
    def normalize_summary(cls, value: str) -> str:
        cleaned = fix_indefinite_articles(" ".join(str(value or "").split()))
        if not cleaned:
            raise ValueError("summary must not be blank")
        return cleaned


CategoryNarrative = CategorySummary


class RoleAlignmentItem(BaseModel):
    """How assessment results align with one job capability priority."""

    capability_key: CapabilityKey
    capability_label: str
    importance: Importance
    alignment: Alignment
    confidence: Confidence
    evidence: str = Field(
        description="1-2 sentences naming the assessments and what they suggest."
    )


class CoverageItem(BaseModel):
    """Whether a completed assessment informs one job priority (both tiers)."""

    capability_key: CapabilityKey
    capability_label: str
    importance: Importance
    assessed: bool


class InterviewFocusItem(BaseModel):
    """One concrete interview focus area (v6)."""

    topic: str = Field(min_length=1, description="Short noun phrase.")
    linked_to: str = Field(
        min_length=1, description="The job element, in HR's words where possible."
    )
    why: str = Field(min_length=1, description="One sentence for the interviewer.")
    questions: list[str] = Field(
        min_length=1, max_length=2, description="Open, job-related questions."
    )
    listen_for: str = Field(
        min_length=1,
        description="One sentence on the evidence a well-supported answer contains.",
    )

    @field_validator("topic", "linked_to", "why", mode="before")
    @classmethod
    def normalize_text(cls, value: Any) -> str:
        return _clean_text(value)

    @field_validator("listen_for", mode="before")
    @classmethod
    def normalize_listen_for(cls, value: Any) -> str:
        # Keep the rest of the sentence exactly as written.
        return _LOOK_FOR_PREFIX.sub("", _clean_text(value), count=1)

    @field_validator("questions", mode="before")
    @classmethod
    def clean_questions(cls, value: Any) -> list[str]:
        # Code prints the quotation marks, so strip any the model added.
        return [
            item.strip("\"“”").strip()
            for item in _clean_bullet_list(value)
            if item.strip("\"“”").strip()
        ]


# Top-level sections code can hold for review (v6 section 9.2). A held section
# is blanked and the renderer prints the "being prepared" placeholder instead.
HOLDABLE_SECTIONS: frozenset[str] = frozenset(
    {
        "headline",
        "key_takeaways",
        "executive_summary",
        "priority_coverage",
        "role_alignment",
        "competency_breakdown",
        "category_summaries",
        "strengths",
        "areas_to_explore",
        "work_environment_notes",
        "interview_focus_areas",
        "verify_separately",
        "support_suggestions",
        "reliability_notes",
    }
)


class ReportNarrative(BaseModel):
    """Narrative fields of the MindQ Report produced by Gemini (v6).

    Deliberately has no fit score or hiring recommendation: MindQ does not make
    employment decisions, and the report disclaimer says so.
    """

    headline: str = Field(min_length=1)
    key_takeaways: list[str] = Field(min_length=3, max_length=3)
    executive_summary: str = Field(min_length=1)
    priority_coverage: list[CoverageItem] = Field(default_factory=list)
    # Full tier only; must be empty on the essentials tier (checked in code).
    role_alignment: list[RoleAlignmentItem] = Field(default_factory=list)
    competency_breakdown: list[CompetencyBreakdownItem] = Field(default_factory=list)
    category_summaries: list[CategorySummary] = Field(default_factory=list)
    strengths: list[str] = Field(min_length=2, max_length=6)
    areas_to_explore: list[str] = Field(min_length=2, max_length=6)
    work_environment_notes: list[str] = Field(default_factory=list, max_length=4)
    interview_focus_areas: list[InterviewFocusItem] = Field(min_length=3, max_length=6)
    verify_separately: list[str] = Field(default_factory=list)
    support_suggestions: list[str] = Field(default_factory=list, max_length=3)
    reliability_notes: list[str] = Field(default_factory=list)
    # Set by code (never by Gemini) when a section is held for review.
    held_sections: list[str] = Field(default_factory=list)

    @field_validator(
        "key_takeaways",
        "strengths",
        "areas_to_explore",
        "work_environment_notes",
        "verify_separately",
        "support_suggestions",
        "reliability_notes",
        mode="before",
    )
    @classmethod
    def clean_bullets(cls, value: Any) -> list[str]:
        return _clean_bullet_list(value)

    @field_validator("headline", "executive_summary", mode="after")
    @classmethod
    def normalize_prose(cls, value: str) -> str:
        cleaned = fix_indefinite_articles(" ".join(str(value or "").split()))
        if not cleaned:
            raise ValueError("must not be blank")
        return cleaned

    @model_validator(mode="after")
    def order_interview_focus(self) -> ReportNarrative:
        """Order interview items as v6 asks, keeping every item.

        v6: cover the job's Critical priorities first, then the clearest areas
        to explore, then untested Critical or Important priorities. The sort
        is stable, so Gemini's order holds within each group, and it is
        idempotent, so stored narratives are ordered the same way on read.
        """
        critical_labels = [
            item.capability_label.casefold()
            for item in self.priority_coverage
            if item.importance == "critical" and item.capability_label.strip()
        ] + [
            CAPABILITY_LABELS[item.capability_key].casefold()
            for item in self.priority_coverage
            if item.importance == "critical"
        ]

        def rank(item: InterviewFocusItem) -> int:
            linked = item.linked_to.casefold()
            is_critical = "(critical)" in linked or any(
                label in linked for label in critical_labels
            )
            if _NOT_ASSESSED in linked:
                return 2 if is_critical else 3
            return 0 if is_critical else 1

        ordered = sorted(self.interview_focus_areas, key=rank)
        if ordered != self.interview_focus_areas:
            self.interview_focus_areas = ordered
        return self

    def without_held_sections(self) -> ReportNarrative:
        """Copy with every held section emptied, for client-facing payloads.

        The stored narrative keeps the original text for the MindQ team; the
        client never receives a held section's content, only the placeholder
        the renderer prints for each name in ``held_sections``.

        Returns:
            A copy (unvalidated, so empty required lists are allowed).
        """
        held = [name for name in self.held_sections if name in HOLDABLE_SECTIONS]
        if not held:
            return self
        blank: dict[str, Any] = {}
        for name in held:
            blank[name] = "" if isinstance(getattr(self, name), str) else []
        return self.model_copy(update=blank)

    def summaries_by_key(self) -> dict[str, str]:
        """Map ``assessment_key`` → sentence (first occurrence wins).

        Returns:
            Lookup used to merge Gemini prose onto server-computed scores.
        """
        out: dict[str, str] = {}
        for item in self.competency_breakdown:
            out.setdefault(item.assessment_key.strip(), item.performance_summary)
        return out

    def narratives_by_key(self) -> dict[str, CompetencyBreakdownItem]:
        """Map ``assessment_key`` → full breakdown item (first occurrence wins).

        Returns:
            Lookup used to merge role_relevance and subscale_notes onto scores.
        """
        out: dict[str, CompetencyBreakdownItem] = {}
        for item in self.competency_breakdown:
            out.setdefault(item.assessment_key.strip(), item)
        return out

    def summaries_by_category(self) -> dict[str, str]:
        """Map psychometric category → pillar summary (first occurrence wins).

        Returns:
            Lookup used to merge Gemini prose onto server-computed pillars.
        """
        out: dict[str, str] = {}
        for item in self.category_summaries:
            out.setdefault(item.category, item.summary)
        return out


# Temporary alias while call sites migrate to ReportNarrative.
ReportSynthesis = ReportNarrative


# Hand-written JSON Schema for Gemini (no additionalProperties / $defs).
# Array minItems/maxItems omitted — enforced by Pydantic after parse.
REPORT_NARRATIVE_JSON_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "key_takeaways": {"type": "array", "items": {"type": "string"}},
        "executive_summary": {"type": "string"},
        "priority_coverage": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "capability_key": {
                        "type": "string",
                        "enum": sorted(CAPABILITY_KEYS),
                    },
                    "capability_label": {"type": "string"},
                    "importance": {
                        "type": "string",
                        "enum": ["critical", "important", "helpful"],
                    },
                    "assessed": {"type": "boolean"},
                },
                "required": [
                    "capability_key",
                    "capability_label",
                    "importance",
                    "assessed",
                ],
            },
        },
        "role_alignment": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "capability_key": {
                        "type": "string",
                        "enum": sorted(CAPABILITY_KEYS),
                    },
                    "capability_label": {"type": "string"},
                    "importance": {
                        "type": "string",
                        "enum": ["critical", "important", "helpful"],
                    },
                    "alignment": {
                        "type": "string",
                        "enum": [
                            "results_strongly_align",
                            "results_partly_align",
                            "results_show_less_alignment",
                            "not_assessed",
                        ],
                    },
                    "confidence": {
                        "type": "string",
                        "enum": ["high", "moderate", "low"],
                    },
                    "evidence": {"type": "string"},
                },
                "required": [
                    "capability_key",
                    "capability_label",
                    "importance",
                    "alignment",
                    "confidence",
                    "evidence",
                ],
            },
        },
        "competency_breakdown": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "assessment_key": {"type": "string"},
                    "assessment_name": {"type": "string"},
                    "performance_summary": {"type": "string"},
                    "role_relevance": {"type": "string"},
                    "subscale_notes": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "subscale_key": {"type": "string"},
                                "note": {"type": "string"},
                            },
                            "required": ["subscale_key", "note"],
                        },
                    },
                },
                "required": [
                    "assessment_key",
                    "assessment_name",
                    "performance_summary",
                    "role_relevance",
                ],
            },
        },
        "category_summaries": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "enum": ["Cognitive", "Personality", "Behavioral"],
                    },
                    "summary": {"type": "string"},
                },
                "required": ["category", "summary"],
            },
        },
        "strengths": {"type": "array", "items": {"type": "string"}},
        "areas_to_explore": {"type": "array", "items": {"type": "string"}},
        "work_environment_notes": {"type": "array", "items": {"type": "string"}},
        "interview_focus_areas": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string"},
                    "linked_to": {"type": "string"},
                    "why": {"type": "string"},
                    "questions": {"type": "array", "items": {"type": "string"}},
                    "listen_for": {"type": "string"},
                },
                "required": ["topic", "linked_to", "why", "questions", "listen_for"],
            },
        },
        "verify_separately": {"type": "array", "items": {"type": "string"}},
        "support_suggestions": {"type": "array", "items": {"type": "string"}},
        "reliability_notes": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "headline",
        "key_takeaways",
        "executive_summary",
        "priority_coverage",
        "role_alignment",
        "competency_breakdown",
        "category_summaries",
        "strengths",
        "areas_to_explore",
        "work_environment_notes",
        "interview_focus_areas",
        "verify_separately",
        "support_suggestions",
        "reliability_notes",
    ],
}

# Back-compat alias for scripts still importing the old name.
REPORT_SYNTHESIS_JSON_SCHEMA = REPORT_NARRATIVE_JSON_SCHEMA
