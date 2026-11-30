import uuid
from datetime import datetime
from typing import Annotated, Any, Literal, Optional
from pydantic import BaseModel, EmailStr, ConfigDict, Field, StringConstraints, field_validator, model_validator

from app.schemas.question_payload import rewrite_local_media_url


# Keep in sync with ``client_package.ANSWER_KEYS`` — candidate portal defense in depth.
# Anything a candidate could use to reverse-engineer scoring must stay here.
_ANSWER_KEY_ALIASES = (
    "correct_answer",
    "correct_answer_or_rubric",
    "correct_option",
    "benchmark_rubric",
    "evaluation_rubric",
    "answer",
    "scoring_key",
    "scoring_profile",
    "is_correct",
    "correct_keys",
    "option_weights",
    "weight",
    "weights",
    "points",
    "accepted_answers",
    "reverse_scored",
    "sme_rationale",
    "facet",
    "facet_scores",
    "builder_type",
    "match",
)


def strip_answer_keys(questions: list[Any] | None) -> list[dict[str, Any]]:
    """Copy stored JSONB questions and drop answer keys before they leave the API.

    Args:
        questions: Raw `assessments.questions` JSONB payload.

    Returns:
        A new list of question dicts with scoring keys removed. The source list
        is never mutated so a later session commit cannot persist a stripped
        question bank.
    """
    sanitized: list[dict[str, Any]] = []
    for raw in questions or []:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        for key in _ANSWER_KEY_ALIASES:
            item.pop(key, None)
        if "media_url" in item:
            item["media_url"] = rewrite_local_media_url(item.get("media_url"))
        sanitized.append(item)
    return sanitized


class CandidateBase(BaseModel):
    full_name: str
    email: EmailStr


class CandidateInviteRequest(BaseModel):
    candidate_email: EmailStr
    package_id: uuid.UUID
    corporate_id: uuid.UUID


class CandidateInviteResponse(BaseModel):
    id: uuid.UUID
    candidate_email: EmailStr
    package_id: uuid.UUID
    access_code: str
    status: str = "pending"


class BulkCandidateInviteRequest(BaseModel):
    """Ops payload: invite many candidates to one package by email list."""

    emails: list[EmailStr] = Field(..., min_length=1, max_length=100)


class BulkCandidateInviteResult(BaseModel):
    """Per-email outcome for a bulk candidate invite."""

    email: EmailStr
    status: Literal["invited", "skipped", "error"]
    access_code: str | None = None
    detail: str | None = None


class BulkCandidateInviteResponse(BaseModel):
    """Summary of a bulk candidate invite run."""

    invited_count: int
    skipped_count: int
    error_count: int
    results: list[BulkCandidateInviteResult]


_NAME = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
_FULL_NAME = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
]
_ACCESS_CODE = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=36)
]


def _normalize_email(value: str) -> str:
    """Canonical stored form: trimmed, lower-case (matches the DB CHECK)."""
    return str(value).strip().lower()


class CandidateAuthOtpSendRequest(BaseModel):
    """Ask for a one-time code for the submitted access code + identity."""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    access_code: _ACCESS_CODE
    first_name: _NAME
    full_name: _FULL_NAME
    terms_accepted: Literal[True]

    _lower_email = field_validator("email")(_normalize_email)


class CandidateOtpChallengeResponse(BaseModel):
    """Proof that a code was sent. ``temp_token`` cannot call candidate APIs."""

    model_config = ConfigDict(extra="forbid")

    status: str = "otp_required"
    temp_token: Annotated[str, StringConstraints(min_length=20, max_length=4096)]


class CandidateAuthOtpVerifyRequest(BaseModel):
    """Candidate OTP verification payload; success returns a candidate session."""

    model_config = ConfigDict(extra="forbid")

    first_name: _NAME
    full_name: _FULL_NAME
    email: EmailStr
    access_code: _ACCESS_CODE
    temp_token: Annotated[str, StringConstraints(strip_whitespace=True, min_length=20, max_length=4096)]
    otp_code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=6, max_length=6, pattern=r"^\d{6}$")]
    terms_accepted: Literal[True]

    _lower_email = field_validator("email")(_normalize_email)


class CandidateResponse(CandidateBase):
    id: uuid.UUID
    first_name: Optional[str] = None
    corporate_id: uuid.UUID
    package_id: uuid.UUID
    access_code: str
    logged_in_at: Optional[datetime] = None
    terms_accepted_at: Optional[datetime] = None
    created_at: datetime
    token: Optional[str] = None

    package_title: Optional[str] = None
    status: Optional[str] = None
    progress: Optional[str] = None
    score: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class CandidateProgressResponse(BaseModel):
    id: uuid.UUID
    assessment_id: uuid.UUID
    status: str
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    score: Optional[float] = None

    model_config = ConfigDict(from_attributes=True)


class CandidateQuestion(BaseModel):
    """Public question payload. Extra keys (correct_answer, is_correct, …) are dropped."""

    model_config = ConfigDict(extra="ignore")

    id: str
    text: str = ""
    type: str
    options: list[str] = Field(default_factory=list)
    allow_multiple: bool = False
    media_url: Optional[str] = None
    # Presentation-only per-question disclaimer; not an answer key, so it is
    # deliberately absent from _ANSWER_KEY_ALIASES above.
    show_disclaimer: bool = False
    disclaimer_text: Optional[str] = None
    likert_label_1: Optional[str] = None
    likert_label_5: Optional[str] = None
    scale_labels: Optional[list[str]] = None
    scale_values: Optional[list[int]] = None

    @model_validator(mode="before")
    @classmethod
    def fold_likert_option_objects(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        if str(data.get("type") or "").lower() != "likert":
            return data
        opts = data.get("options")
        if not isinstance(opts, list) or not opts or not isinstance(opts[0], dict):
            return data
        folded = dict(data)
        labels: list[str] = []
        values: list[int] = []
        for index, row in enumerate(opts):
            if not isinstance(row, dict):
                continue
            labels.append(str(row.get("label") or "").strip())
            raw = row.get("value", index + 1)
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) or int(raw) != raw:
                values.append(index + 1)
            else:
                values.append(int(raw))
        folded["options"] = []
        if not folded.get("scale_labels"):
            folded["scale_labels"] = labels
        folded["scale_values"] = folded.get("scale_values") or values
        return folded

    @field_validator("id", mode="before")
    @classmethod
    def coerce_id(cls, value: Any) -> str:
        return str(value)

    @field_validator("options", mode="before")
    @classmethod
    def coerce_options(cls, value: Any) -> list:
        if not value:
            return []
        if isinstance(value, list) and value and isinstance(value[0], dict):
            return [str(row.get("label") or row.get("text") or "") for row in value]
        return value

    @field_validator("allow_multiple", mode="before")
    @classmethod
    def coerce_allow_multiple(cls, value: Any) -> bool:
        return bool(value)


class CandidateTestResponse(BaseModel):
    """GET /candidate/test/{id} — questions are typed so answer keys cannot leak."""

    model_config = ConfigDict(from_attributes=True, extra="ignore")

    id: uuid.UUID
    title: str
    description: Optional[str] = None
    module_kind: Literal["psychometric", "technical"] = "technical"
    time_limit_minutes: Optional[int] = None
    duration_seconds: Optional[int] = None
    timer_mode: str = "flexible"
    shuffle_questions: bool = False
    # Module-level candidate notices (presentation-only, test-level so they
    # render on every question; distinct from the per-question disclaimer).
    show_top_disclaimer: bool = False
    top_disclaimer_text: Optional[str] = None
    show_confidentiality_notice: bool = False
    confidentiality_notice_text: Optional[str] = None
    started_at: Optional[datetime] = None
    # Immutable display deadline (started_at + duration); null when untimed / not started.
    expires_at: Optional[datetime] = None
    # Write-lock deadline (expires_at + grace); null when untimed / not started.
    write_expires_at: Optional[datetime] = None
    # Server UTC clock for client offset: offsetMs = Date.parse(server_now) - Date.now().
    server_now: Optional[datetime] = None
    # Server-computed display countdown seed; null when untimed.
    remaining_seconds: Optional[int] = None
    # Seconds until write lock (duration + grace); client expire seed.
    write_remaining_seconds: Optional[int] = None
    questions: list[CandidateQuestion] = Field(default_factory=list)
    answers: dict[str, Any] = Field(default_factory=dict)
