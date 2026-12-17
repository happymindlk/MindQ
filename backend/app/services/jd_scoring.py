"""MindQ Report synthesis (Gemini): narrative sections for the v6 report.

Generated only in background tasks: after the last test is submitted, and when
a report view finds the cache missing, stale, or failed.
Report views read the cache via ``read_cached`` and never wait on Gemini.
Answer keys are stripped from evidence.
The cache key covers the prompt version, the report tier, the role brief, and
the completed scores, so a prompt change, a plan change or a re-graded
assessment regenerates the synthesis.

Outcomes are persisted on ``candidate_evaluations.status``: ``ok`` rows carry the
payload; ``failed`` rows carry ``last_error`` and are retried when a report is opened;
``held_for_review`` keeps the payload, lists the affected sections in
``held_sections`` (renderers print a placeholder there) and does not auto-retry
on reopen.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import SessionLocal
from app.exceptions import SynthesisCapExceeded
from app.models.assessment import Assessment
from app.models.candidate import Candidate
from app.models.candidate_evaluation import CandidateEvaluation
from app.models.candidate_progress import CandidateProgress
from app.models.candidate_response import CandidateResponse
from app.models.package import Package
from app.prompts.jd_scoring import PROMPT_VERSION, SYSTEM_INSTRUCTION, build_user_prompt
from app.schemas.candidate import CandidateQuestion
from app.schemas.jd_evaluation import (
    CAPABILITY_KEYS,
    CAPABILITY_LABELS,
    CAPABILITY_SOURCES,
    HOLDABLE_SECTIONS,
    REPORT_NARRATIVE_JSON_SCHEMA,
    ReportNarrative,
)
from app.services.gemini_client import (
    run_gemini_call,
    GeminiUnavailable,
    extract_usage,
    generate_content_sync,
    overall_deadline_seconds,
    served_model,
)
from app.services.instrument_results import sjt_item_tier
from app.services.profiles import DerivedProfile
from app.services.package_completion import package_deadline_passed
from app.services.report_synthesis import (
    ModuleOutcome,
    build_module_outcomes,
    load_catalog_categories,
    outcomes_fingerprint,
    prompt_assessments,
)
from app.services.alignment_check import alignment_problems, correct_alignment_labels
from app.services.report_tier import ReportTier, report_tier_for_package
from app.services.v6_rule_check import (
    apply_rule_fallbacks,
    find_rule_hits,
    RuleHit,
    rule_retry_lines,
)
from app.services.scoring import _extract_answer, _parse_number, crt_credit, sjt_credit
from app.synthesis_limits import MAX_CANDIDATE_SYNTHESIS_ATTEMPTS

logger = logging.getLogger(__name__)

CompleteFn = Callable[[str], str]

EVAL_STATUS_OK = "ok"
EVAL_STATUS_FAILED = "failed"
EVAL_STATUS_HELD = "held_for_review"
BANNED_LANGUAGE_ERROR = "banned_language_held_for_review"
# v6 section 9.2: printed by the renderers in place of a held section.
HELD_SECTION_TEXT = "This section is being prepared by the MindQ team"
_ERROR_MAX_CHARS = 1000
# Wording and v6 rule checks (hard list, flagged interview question, watch
# list, raw score / certainty / fit / data-quality area) share ONE combined
# rewrite that lists every hit. What is left afterwards is settled in code:
# hard or question hits hold the section, watch words are accepted and logged,
# rule breaks are fixed where safe or accepted and logged.
_CORRECTION_RETRIES = 1
# Cap reasoning so synthesis finishes in ~8–12s instead of unbounded thinking.
SYNTHESIS_THINKING_BUDGET = 512
# Per-attempt client timeout. SDK ``HttpOptions.timeout`` is milliseconds.
SYNTHESIS_TIMEOUT_MS = 60_000
# Transient 429 / 503 / network timeouts within a single Gemini run.
SYNTHESIS_MAX_ATTEMPTS = 3
# Hard lifetime cap on discrete synthesis *runs* per candidate (cost-drain);
# defined in ``app.synthesis_limits`` and re-exported here. In-run capacity
# retries are not counted. ``get_or_evaluate`` claims one slot per run and
# refunds it when the run never got a completion back from the provider.
# Headroom kept between the synthesis deadline and the ARQ job timeout, so a
# slow run times out (and records ``failed``) instead of being killed by ARQ.
SYNTHESIS_JOB_HEADROOM_SECONDS = 30
# Run-lock TTL margin above the synthesis deadline.
SYNTHESIS_RUN_LOCK_GRACE_SECONDS = 30
# Report polling re-reads the cache every few seconds. ``claim_report_refresh``
# uses this window so a persistent provider outage cannot turn each poll into
# a paid Gemini call. A failed row itself always requests a refresh on open.
# held_for_review never auto-retries.
FAILED_RETRY_COOLDOWN = timedelta(minutes=5)


def synthesis_cap_reached(
    attempt_count: int | None,
    *,
    max_attempts: int = MAX_CANDIDATE_SYNTHESIS_ATTEMPTS,
) -> bool:
    """True when this candidate has exhausted their synthesis budget.

    Args:
        attempt_count: Persisted ``candidates.synthesis_attempt_count``.
        max_attempts: Lifetime run cap (``MAX_CANDIDATE_SYNTHESIS_ATTEMPTS``).

    Returns:
        True when ``attempt_count >= max_attempts``.
    """
    return int(attempt_count or 0) >= int(max_attempts)


def assert_synthesis_attempt_allowed(
    attempt_count: int | None,
    *,
    max_attempts: int = MAX_CANDIDATE_SYNTHESIS_ATTEMPTS,
) -> None:
    """Raise when a new synthesis run would exceed the per-candidate cap.

    Args:
        attempt_count: Persisted attempt counter before claiming a new run.
        max_attempts: Lifetime run cap (``MAX_CANDIDATE_SYNTHESIS_ATTEMPTS``).

    Raises:
        SynthesisCapExceeded: Budget already exhausted.
    """
    if synthesis_cap_reached(attempt_count, max_attempts=max_attempts):
        raise SynthesisCapExceeded()


def synthesis_deadline_seconds() -> float:
    """Wall-clock budget for one synthesis run, inside the ARQ job window.

    ``overall_deadline_seconds`` covers every retry, backoff and fallback
    model, which in the background profile exceeds ``ARQ_JOB_TIMEOUT``. ARQ
    would then cancel the job mid-run, leaving no ``failed`` row behind.

    Returns:
        ``min(overall_deadline_seconds(), ARQ_JOB_TIMEOUT - headroom)``, at
        least one second.
    """
    job_window = float(settings.ARQ_JOB_TIMEOUT) - SYNTHESIS_JOB_HEADROOM_SECONDS
    return max(1.0, min(overall_deadline_seconds(), job_window))


# --- cross-process synthesis run lock ------------------------------------------------

# Process-memory fallback when Redis is unavailable: candidate -> (token, taken_at).
_local_run_locks: dict[UUID, tuple[str, float]] = {}
_RELEASE_RUN_LOCK_LUA = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then "
    "return redis.call('del', KEYS[1]) else return 0 end"
)


def _run_lock_key(candidate_id: UUID) -> str:
    return f"mindq:synthesis_run:{candidate_id}"


def synthesis_run_lock_ttl_seconds() -> int:
    """TTL for locks that must outlive one synthesis run (deadline + grace)."""
    return int(synthesis_deadline_seconds()) + 1 + SYNTHESIS_RUN_LOCK_GRACE_SECONDS


def _arq_pool() -> Any:
    # Lazy: app.jobs imports background, which imports this module.
    from app.jobs.settings import get_arq_pool

    return get_arq_pool()


async def acquire_synthesis_run_lock(
    candidate_id: UUID, *, now: float | None = None
) -> str | None:
    """Take the per-candidate synthesis run lock (Redis ``SET NX EX``).

    Shared by every API and worker process through Redis; falls back to a
    process-memory lock with the same TTL when Redis is missing or erroring.

    Args:
        candidate_id: Candidate about to synthesize.
        now: Monotonic clock override for the in-memory fallback (tests).

    Returns:
        An ownership token to pass to ``release_synthesis_run_lock``, or
        ``None`` when another run holds the lock.
    """
    token = uuid4().hex
    ttl = synthesis_run_lock_ttl_seconds()
    pool = _arq_pool()
    if pool is not None:
        try:
            acquired = await pool.set(_run_lock_key(candidate_id), token, ex=ttl, nx=True)
            return token if acquired else None
        except Exception:  # noqa: BLE001 - fall back to process memory
            logger.warning(
                "synthesis_run_lock_redis_failed candidate_id=%s", candidate_id
            )
    current = time.monotonic() if now is None else now
    held = _local_run_locks.get(candidate_id)
    if held is not None and current - held[1] < ttl:
        return None
    _local_run_locks[candidate_id] = (token, current)
    return token


async def release_synthesis_run_lock(candidate_id: UUID, token: str) -> None:
    """Release the run lock only if ``token`` still owns it. Never raises.

    Args:
        candidate_id: Candidate whose lock to release.
        token: Value returned by ``acquire_synthesis_run_lock``.
    """
    held = _local_run_locks.get(candidate_id)
    if held is not None and held[0] == token:
        _local_run_locks.pop(candidate_id, None)
    pool = _arq_pool()
    if pool is None:
        return
    try:
        await pool.eval(_RELEASE_RUN_LOCK_LUA, 1, _run_lock_key(candidate_id), token)
    except Exception:  # noqa: BLE001 - the TTL expires the lock anyway
        logger.warning(
            "synthesis_run_lock_release_failed candidate_id=%s", candidate_id
        )


def reset_synthesis_run_locks() -> None:
    """Drop in-process run locks (tests)."""
    _local_run_locks.clear()


class _CompletionCounter:
    """Wraps a completer and counts completions the provider returned.

    A synthesis attempt only counts against the cap when at least one
    completion came back; calls are made on the Gemini executor thread.
    ``calls`` counts every synthesis attempt, including ones that raised.
    """

    def __init__(self, inner: CompleteFn) -> None:
        self._inner = inner
        self.returned = 0
        self.calls = 0

    def __call__(self, prompt: str) -> str:
        self.calls += 1
        raw = self._inner(prompt)
        self.returned += 1
        return raw


CacheState = Literal[
    "ok", "skipped", "missing", "stale", "failed", "held_for_review", "capped"
]


@dataclass(frozen=True)
class CachedSynthesis:
    """Result of a read-only synthesis cache lookup.

    Attributes:
        narrative: Stored synthesis when ``state`` is ``ok`` or ``held_for_review``.
        state: ``ok`` (usable), ``held_for_review`` (payload kept, no auto-retry),
            ``skipped`` (no role brief or outcomes), ``missing`` (never generated),
            ``stale`` (scores, role, or prompt changed), or ``failed`` (last
            attempt failed for these inputs).
        needs_refresh: True when a background regeneration should be queued.
    """

    narrative: ReportNarrative | None
    state: CacheState
    needs_refresh: bool


# Echoed / structural fields Gemini must copy; never scan these for wording.
_SKIP_WORDING_KEYS = frozenset(
    {
        "assessment_key",
        "assessment_name",
        "capability_key",
        "capability_label",
        "importance",
        "alignment",
        "confidence",
        "category",
        "subscale_key",
        "assessed",
        # HR's own wording about the job element (v6 scans topic, why,
        # questions and listen_for, not linked_to).
        "linked_to",
        "held_sections",
    }
)

# Hard list: reject after targeted retries. Longest phrases first.
_HARD_PHRASES: tuple[str, ...] = (
    "mood swings",
    "red flag",
    "poor performer",
    "moody",
    "anxious",
    "neurotic",
    "unstable",
    "dishonest",
    "deceitful",
    "untrustworthy",
    "manipulative",
    "arrogant",
    "lazy",
    "immature",
    "unfit",
    "disqualifying",
)
# Watch list: retry once, then accept and log. Skip if the word is in the JD.
_WATCH_PHRASES: tuple[str, ...] = (
    "high risk",
    "emotional",
    "emotionally",
    "nervous",
    "anxiety",
    "fragile",
    "weak",
    "cold",
    "aggressive",
    "failed",
    "fail",
)


def _compile_word_pattern(phrases: tuple[str, ...]) -> re.Pattern[str]:
    """Build a whole-word, case-insensitive matcher for a phrase list.

    Args:
        phrases: Phrases ordered longest-first when overlaps matter.

    Returns:
        Compiled regex that matches any phrase as a whole word.
    """
    return re.compile(
        r"(?<!\w)("
        + "|".join(re.escape(p).replace(r"\ ", r"[\s\-]+") for p in phrases)
        + r")(?!\w)",
        re.IGNORECASE,
    )


# Interview question check (v6 section 5): a question must never mention the
# assessments or touch on personal or protected matters. Plural forms count.
_QUESTION_TERMS: tuple[str, ...] = (
    "assessment",
    "test",
    "score",
    "result",
    "report",
    "personality",
    "extravert",
    "introvert",
    "neurotic",
    "stress",
    "anxious",
    "health",
    "family",
    "married",
    "children",
    "age",
    "religion",
)


_HARD_PATTERN = _compile_word_pattern(_HARD_PHRASES)
_WATCH_PATTERN = _compile_word_pattern(_WATCH_PHRASES)
_QUESTION_PATTERN = re.compile(
    r"(?<!\w)(" + "|".join(re.escape(t) for t in _QUESTION_TERMS) + r")s?(?!\w)",
    re.IGNORECASE,
)
_SNIPPET_RADIUS = 60
# ``question``: a flagged interview question (one retry, then held for review).
Severity = Literal["hard", "watch", "question"]


@dataclass(frozen=True)
class BannedMatch:
    """One wording hit with JSON path, local prose context, and severity.

    Attributes:
        field: JSON path of the string that matched (e.g. ``strengths[0]``).
        match: Matched phrase (lowercase).
        context: ~60 characters of surrounding text with newlines collapsed.
        severity: ``hard`` (hold after retries) or ``watch`` (retry then accept).
    """

    field: str
    match: str
    context: str
    severity: Severity = "hard"


class JdScoringUnavailable(GeminiUnavailable):
    """Gemini is not configured or returned unusable JD-fit output."""


class BannedLanguageError(JdScoringUnavailable):
    """Hard-list wording remained after targeted retries (legacy raise path)."""

    def __init__(self, matches: list[BannedMatch] | list[str]) -> None:
        if matches and isinstance(matches[0], BannedMatch):
            self.details: list[BannedMatch] = list(matches)  # type: ignore[arg-type]
            self.matches = [item.match for item in self.details]
        else:
            self.matches = [str(item) for item in matches]
            self.details = []
        super().__init__(f"{BANNED_LANGUAGE_ERROR}: {', '.join(self.matches)}")


class HeldForReviewError(Exception):
    """Hard-list wording or a flagged interview question after retries.

    The narrative is kept intact (for the MindQ team) with ``held_sections``
    listing the affected sections; renderers print ``HELD_SECTION_TEXT`` there.
    """

    def __init__(
        self,
        narrative: ReportNarrative,
        matches: list[BannedMatch],
        *,
        model: str | None = None,
        usage: dict[str, Any] | None = None,
    ) -> None:
        self.narrative = narrative
        self.details = list(matches)
        self.matches = [item.match for item in self.details]
        self.model = model
        self.usage = usage
        super().__init__(f"{BANNED_LANGUAGE_ERROR}: {', '.join(self.matches)}")

class ModelText(str):
    """Completion text tagged with the model and usage that served it."""

    model: str | None = None
    usage: dict[str, Any] | None = None

    @classmethod
    def tagged(
        cls,
        text: str,
        model: str | None,
        usage: dict[str, Any] | None = None,
    ) -> ModelText:
        """Tag completion text with serving model and optional usage.

        Args:
            text: Raw model completion.
            model: Serving model id (fallback-aware).
            usage: Token / cost dict from ``extract_usage``.

        Returns:
            ``ModelText`` subclass instance.
        """
        out = cls(text)
        out.model = model
        out.usage = usage
        return out


def evaluation_is_ok(row: CandidateEvaluation | None) -> bool:
    """True when a stored evaluation row is a clean ``ok`` synthesis.

    Args:
        row: ``candidate_evaluations`` row (may be None).

    Returns:
        Whether readers should treat the row as a successful synthesis.
    """
    return bool(
        row is not None
        and (getattr(row, "status", None) or EVAL_STATUS_OK) == EVAL_STATUS_OK
        and isinstance(row.payload, dict)
        and row.payload
    )


def evaluation_is_readable(row: CandidateEvaluation | None) -> bool:
    """True when a stored row has a payload that may be shown on the report.

    Includes ``held_for_review`` (placeholder executive summary, rest intact).

    Args:
        row: ``candidate_evaluations`` row (may be None).

    Returns:
        Whether ``row.payload`` is safe to render.
    """
    if row is None or not isinstance(row.payload, dict) or not row.payload:
        return False
    status = getattr(row, "status", None) or EVAL_STATUS_OK
    return status in {EVAL_STATUS_OK, EVAL_STATUS_HELD}


def hash_job_description(job_description: str) -> str:
    return hashlib.sha256(job_description.strip().encode("utf-8")).hexdigest()


def synthesis_cache_key(
    job_description: str,
    outcomes: list[ModuleOutcome],
    report_tier: ReportTier = "full",
) -> str:
    """Cache key for a stored synthesis (v6 section 9).

    Args:
        job_description: Resolved role brief.
        outcomes: Completed module outcomes the synthesis is written against.
        report_tier: ``essentials`` or ``full``, from the package plan.

    Returns:
        Hex SHA-256 over prompt version, report tier, role brief, and completed
        scores.
    """
    material = "\n".join(
        (
            PROMPT_VERSION,
            report_tier,
            hash_job_description(job_description),
            outcomes_fingerprint(outcomes),
        )
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def resolve_job_description(package: Package | None) -> str:
    """Return the JD text used for fit scoring.

    Many packages ship without a pasted JD; scoring against the role/title still
    yields a useful executive summary instead of silently skipping.

    Args:
        package: Candidate's package (may be None).

    Returns:
        Description when present, else a synthesized role brief, else "".
    """
    if package is None:
        return ""
    description = (package.description or "").strip()
    if description:
        return description
    role = (getattr(package, "target_role", None) or package.title or "").strip()
    if not role:
        return ""
    # Same question/answer format as the job description PDF (v6 section 4);
    # every other question is absent, so the priorities count as not provided.
    return f"Job title\n{role}"


def _complete_profile(progress: CandidateProgress | None) -> dict[str, Any] | None:
    """Return the LLM-facing interpersonal profile when the resolver completed.

    Args:
        progress: Candidate progress row (may be None).

    Returns:
        ``{"resolver", "version", **data}`` for complete profiles, else None.
    """
    raw = getattr(progress, "derived_profile", None) if progress is not None else None
    if not raw:
        return None
    try:
        profile = DerivedProfile.model_validate(raw)
    except ValidationError:
        logger.warning(
            "jd_evidence_invalid_derived_profile assessment_id=%s",
            getattr(progress, "assessment_id", None),
        )
        return None
    if profile.status != "complete":
        return None
    return {"resolver": profile.resolver, "version": profile.version, **profile.data}


def _competency(question: dict[str, Any]) -> str | None:
    text = str(question.get("facet") or question.get("evaluated_competency") or "").strip()
    return text or None


def _is_blank(answer: Any) -> bool:
    if answer is None:
        return True
    if isinstance(answer, (list, tuple)):
        return not any(str(a).strip() for a in answer)
    return not str(answer).strip()


def _sjt_entry(question: dict[str, Any], text: str, given: Any) -> dict[str, Any]:
    """SJT evidence: theme and credit tier, never the chosen option text.

    Args:
        question: Stored SJT question (with ``option_weights``).
        text: Public scenario text.
        given: Candidate's extracted answer.

    Returns:
        ``{theme, competency, credit, credit_tier}``.
    """
    if isinstance(given, (list, tuple)):
        given = given[0] if given else None
    credit = None if _is_blank(given) else sjt_credit(question, given)
    theme = _competency(question) or (text.strip()[:80] if text else "scenario")
    return {
        "theme": theme,
        "competency": _competency(question),
        "credit": None if credit is None else round(credit, 2),
        "credit_tier": None if credit is None else sjt_item_tier(credit),
    }


_CRT_TRAP_NUMBERS = frozenset({10.0, 0.10, 100.0, 24.0})


def crt_reasoning(question: dict[str, Any], given: Any) -> str:
    """Classify a CRT answer as reflective / intuitive / other / unanswered / ungraded.

    Known lure answers (10 cents, 100 minutes, 24 days) are intuitive; any other
    unaccepted answer is ``other``.

    Args:
        question: Stored CRT question (``accepted_answers``, ``match``).
        given: Candidate's extracted answer.

    Returns:
        One of ``reflective``, ``intuitive``, ``other``, ``unanswered``, ``ungraded``.
    """
    if _is_blank(given):
        return "unanswered"
    credit = crt_credit(question, given)
    if credit is None:
        return "ungraded"
    if credit >= 1.0:
        return "reflective"
    number = _parse_number(given)
    text = str(given).casefold()
    if number in _CRT_TRAP_NUMBERS or "10 cent" in text or "100 minute" in text or "24 day" in text:
        return "intuitive"
    return "other"


def build_evidence(
    assessments: Iterable[Assessment],
    progresses: Iterable[CandidateProgress],
    responses: Iterable[CandidateResponse],
    *,
    withheld: Iterable[UUID] = (),
) -> list[dict[str, Any]]:
    """Public evidence blob: no correct_answer / is_correct keys.

    Args:
        assessments: Package assessments.
        progresses: Candidate progress rows.
        responses: Candidate response rows.
        withheld: Assessments whose scores are not released (Not started on
            an Incomplete report). They are listed by title + status only, so
            reliability notes can mention them but Gemini never sees an empty
            question bank it could summarise under an unscored key.

    Returns:
        One evidence entry per assessment, in package order.
    """
    withheld_ids = set(withheld)
    progress_by_assessment = {p.assessment_id: p for p in progresses}
    responses_by_assessment: dict[UUID, list[CandidateResponse]] = {}
    for response in responses:
        responses_by_assessment.setdefault(response.assessment_id, []).append(response)

    evidence: list[dict[str, Any]] = []
    for assessment in assessments:
        progress = progress_by_assessment.get(assessment.id)
        if assessment.id in withheld_ids:
            evidence.append(
                {
                    "title": assessment.title,
                    "status": "NOT_STARTED",
                    "note": "Not completed before the deadline; no results to report.",
                }
            )
            continue
        resp_map = {
            str(r.question_id): _extract_answer(r.response)
            for r in responses_by_assessment.get(assessment.id, [])
        }
        open_ended: list[dict[str, Any]] = []
        mcq_selected: list[dict[str, Any]] = []
        sjt_choices: list[dict[str, Any]] = []
        crt_answers: list[dict[str, Any]] = []
        for raw in assessment.questions or []:
            if not isinstance(raw, dict):
                continue
            try:
                public = CandidateQuestion.model_validate(raw)
            except Exception:
                logger.warning(
                    "jd_evidence_skip_invalid_question assessment_id=%s", assessment.id
                )
                continue
            raw_given = resp_map.get(public.id)
            qtype = public.type.lower()
            if qtype == "sjt":
                sjt_choices.append(_sjt_entry(raw, public.text, raw_given))
                continue
            given = raw_given
            # Flatten leftover JSON objects so nested key names cannot trip integrity checks.
            if isinstance(given, (dict, list)):
                given = json.dumps(given, ensure_ascii=False, default=str)
            if qtype == "crt":
                crt_answers.append(
                    {
                        "question": public.text,
                        "reasoning": crt_reasoning(raw, raw_given),
                    }
                )
            elif qtype == "open":
                entry: dict[str, Any] = {"question": public.text, "answer": given}
                rubric = raw.get("benchmark_rubric")
                if isinstance(rubric, str) and rubric.strip():
                    entry["benchmark_rubric"] = rubric.strip()
                open_ended.append(entry)
            elif qtype == "likert":
                continue
            elif qtype == "mcq":
                kind = str(getattr(assessment, "module_kind", "") or "technical").lower()
                if kind != "psychometric":
                    mcq_selected.append({"question": public.text, "selected": given})

        score = None
        if progress is not None and progress.score is not None:
            score = float(progress.score)
        entry_out: dict[str, Any] = {
            "title": assessment.title,
            "status": progress.status if progress else "NOT_STARTED",
            "mcq_score": score,
            "mcq": mcq_selected,
            "open_ended": open_ended,
        }
        if sjt_choices:
            entry_out["sjt"] = sjt_choices
        if crt_answers:
            entry_out["crt"] = crt_answers
        profile = _complete_profile(progress)
        # Withhold raw Likert ratings; facet means (and IPC profile) are authoritative.
        if profile is not None:
            entry_out["interpersonal_profile"] = profile
        facet_scores = getattr(progress, "facet_scores", None) if progress is not None else None
        if isinstance(facet_scores, dict) and facet_scores:
            entry_out["facet_means"] = {
                str(name): (
                    {"mean": value.get("mean"), "n": value.get("n")}
                    if isinstance(value, dict)
                    else value
                )
                for name, value in facet_scores.items()
            }
        evidence.append(entry_out)
    return evidence


def _exception_text(exc: BaseException) -> str:
    """Return the message stored on ``candidate_evaluations.last_error``.

    Args:
        exc: Failure raised while synthesizing a report.

    Returns:
        ``str(exc)`` when it is non-empty, otherwise the exception type name.
    """
    message = str(exc).strip()
    return message or type(exc).__name__


def complete_with_gemini(user_prompt: str) -> str:
    from google.genai import types

    try:
        response = generate_content_sync(
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_INSTRUCTION,
                temperature=0.2,
                response_mime_type="application/json",
                response_json_schema=REPORT_NARRATIVE_JSON_SCHEMA,
                thinking_config=types.ThinkingConfig(
                    thinking_budget=SYNTHESIS_THINKING_BUDGET,
                ),
                http_options=types.HttpOptions(
                    timeout=SYNTHESIS_TIMEOUT_MS,
                    retry_options=types.HttpRetryOptions(attempts=1),
                ),
            ),
            attempts=SYNTHESIS_MAX_ATTEMPTS,
        )
    except GeminiUnavailable as exc:
        raise JdScoringUnavailable(str(exc)) from exc
    text = (getattr(response, "text", None) or "").strip()
    if not text:
        raise JdScoringUnavailable("Gemini returned an empty response")
    model = served_model(response, settings.GEMINI_MODEL)
    return ModelText.tagged(
        text,
        model,
        extract_usage(response, settings.GEMINI_MODEL).as_dict(),
    )


def parse_evaluation_json(raw: str) -> ReportNarrative:
    """Accept raw JSON, including accidental markdown fences from the model."""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:].lstrip()
    return ReportNarrative.model_validate_json(text)


def _snippet_around(text: str, start: int, end: int) -> str:
    """Return ~60 characters of surrounding context with newlines collapsed.

    Args:
        text: Full string that contained the match.
        start: Match start index in ``text``.
        end: Match end index in ``text``.

    Returns:
        Whitespace-normalized snippet centered on the match.
    """
    raw = text[max(0, start - _SNIPPET_RADIUS) : min(len(text), end + _SNIPPET_RADIUS)]
    return " ".join(raw.split())


def _jd_contains_word(job_description: str, word: str) -> bool:
    """True when ``word`` appears as a whole word in the job description.

    Args:
        job_description: HR-supplied job description text.
        word: Matched watch-list phrase.

    Returns:
        Whether the job description itself uses the word.
    """
    pattern = re.compile(
        r"(?<!\w)" + re.escape(word).replace(r"\ ", r"[\s\-]+") + r"(?!\w)",
        re.IGNORECASE,
    )
    return bool(pattern.search(job_description or ""))


def find_wording_matches(
    obj: Any,
    *,
    job_description: str = "",
    path: str = "",
) -> list[BannedMatch]:
    """Scan free-text narrative fields for hard- and watch-list wording.

    Skips echoed structural fields (``assessment_name``, ``capability_label``,
    etc.). Watch-list hits that also appear in ``job_description`` are ignored.

    Args:
        obj: Parsed synthesis (model dump or nested structure).
        job_description: HR job description; watch words present here are allowed.
        path: Optional JSON-path prefix for nested walks.

    Returns:
        Deduplicated hits (hard first, then watch) with field path and snippet.
    """
    found: list[BannedMatch] = []
    seen: set[tuple[str, str]] = set()

    def _record(
        value: str, current: str, pattern: re.Pattern[str], severity: Severity
    ) -> None:
        for match in pattern.finditer(value):
            token = match.group(1).lower()
            key = (severity, token)
            if key in seen:
                continue
            if severity == "watch" and _jd_contains_word(job_description, token):
                continue
            seen.add(key)
            found.append(
                BannedMatch(
                    field=current or "<root>",
                    match=token,
                    context=_snippet_around(value, match.start(), match.end()),
                    severity=severity,
                )
            )

    def _walk(value: Any, current: str) -> None:
        if isinstance(value, str):
            _record(value, current, _HARD_PATTERN, "hard")
            _record(value, current, _WATCH_PATTERN, "watch")
        elif isinstance(value, dict):
            for key, child in value.items():
                if key in _SKIP_WORDING_KEYS:
                    continue
                child_path = f"{current}.{key}" if current else str(key)
                _walk(child, child_path)
        elif isinstance(value, (list, tuple)):
            for index, child in enumerate(value):
                child_path = f"{current}[{index}]" if current else f"[{index}]"
                _walk(child, child_path)

    _walk(obj, path)
    return found


def find_banned_matches(
    obj: Any, *, path: str = "", job_description: str = ""
) -> list[BannedMatch]:
    """Scan free-text fields for hard-list wording (watch list excluded).

    Args:
        obj: Parsed synthesis (model dump or nested structure).
        path: Optional JSON-path prefix for nested walks.
        job_description: Unused for hard list; kept for call-site compatibility.

    Returns:
        Hard-list hits only.
    """
    del job_description
    return [
        hit
        for hit in find_wording_matches(obj, path=path)
        if hit.severity == "hard"
    ]


def find_banned_words(obj: Any) -> list[str]:
    """Scan free-text fields for hard-list wording.

    Args:
        obj: Parsed synthesis (model dump or nested structure).

    Returns:
        Deduplicated list of matched hard-list phrases (lowercase).
    """
    return [hit.match for hit in find_banned_matches(obj)]


def find_question_matches(narrative: ReportNarrative | dict[str, Any]) -> list[BannedMatch]:
    """Flag interview questions that mention assessments or personal matters.

    Only ``interview_focus_areas[i].questions[j]`` is scanned (v6 section 5).

    Args:
        narrative: Parsed synthesis or its model dump.

    Returns:
        One ``question``-severity hit per flagged term (first occurrence).
    """
    data = narrative.model_dump() if isinstance(narrative, ReportNarrative) else narrative
    found: list[BannedMatch] = []
    seen: set[str] = set()
    for i, item in enumerate((data or {}).get("interview_focus_areas") or []):
        if not isinstance(item, dict):
            continue
        for j, question in enumerate(item.get("questions") or []):
            text = str(question or "")
            for match in _QUESTION_PATTERN.finditer(text):
                token = match.group(1).lower()
                if token in seen:
                    continue
                seen.add(token)
                found.append(
                    BannedMatch(
                        field=f"interview_focus_areas[{i}].questions[{j}]",
                        match=token,
                        context=_snippet_around(text, match.start(), match.end()),
                        severity="question",
                    )
                )
    return found


_TOP_LEVEL_FIELD = re.compile(r"^([A-Za-z_]+)")


def held_sections_for(matches: Iterable[BannedMatch]) -> list[str]:
    """Top-level report sections touched by unresolved matches.

    Args:
        matches: Hard-list or interview-question hits left after retries.

    Returns:
        Sorted section names (e.g. ``["interview_focus_areas", "strengths"]``).
    """
    out: set[str] = set()
    for hit in matches:
        found = _TOP_LEVEL_FIELD.match(hit.field or "")
        if found and found.group(1) in HOLDABLE_SECTIONS:
            out.add(found.group(1))
    return sorted(out)


def assert_no_banned_words(
    narrative: ReportNarrative, *, job_description: str = ""
) -> None:
    """Raise when any hard-list word appears in free-text narrative fields.

    Args:
        narrative: Validated Gemini synthesis.
        job_description: Unused for hard list; kept for call-site compatibility.

    Raises:
        BannedLanguageError: When one or more hard-list phrases are present.
    """
    del job_description
    details = find_banned_matches(narrative.model_dump())
    if details:
        raise BannedLanguageError(details)


_SEVERITY_ORDER: dict[str, int] = {"hard": 0, "question": 1, "watch": 2}


def _collect_issues(
    narrative: ReportNarrative, job_description: str
) -> tuple[list[BannedMatch], list[RuleHit]]:
    """Run every wording and v6 rule check once and log each hit.

    Args:
        narrative: Validated synthesis.
        job_description: HR text; watch and rule words it uses are skipped.

    Returns:
        ``(word_hits, rule_hits)``. Word hits are ordered hard, question, watch.
    """
    word_hits = sorted(
        find_wording_matches(narrative.model_dump(), job_description=job_description)
        + find_question_matches(narrative),
        key=lambda hit: _SEVERITY_ORDER[hit.severity],
    )
    rule_hits = find_rule_hits(narrative, job_description=job_description)
    for hit in word_hits:
        logger.warning(
            "report_synthesis_wording_match severity=%s field=%s match=%s context=%s",
            hit.severity,
            hit.field,
            hit.match,
            hit.context,
        )
    for each_rule in rule_hits:
        logger.warning(
            "report_synthesis_rule_match rule=%s field=%s match=%s context=%s",
            each_rule.rule,
            each_rule.field,
            each_rule.match,
            each_rule.context,
        )
    return word_hits, rule_hits


def _correction_suffix(word_hits: list[BannedMatch], rule_hits: list[RuleHit]) -> str:
    """Build the single rewrite instruction that lists every hit.

    Args:
        word_hits: Hard, question and watch hits from ``_collect_issues``.
        rule_hits: v6 rule hits from ``_collect_issues``.

    Returns:
        Prompt suffix asking Gemini to fix all of them in one rewrite.
    """
    lines: list[str] = []
    for hit in word_hits:
        if hit.severity == "question":
            lines.append(
                f'- "{hit.match}" in {hit.field}: rewrite this interview question so it '
                "does not mention the assessments, scores or personal matters."
            )
        else:
            lines.append(
                f'- "{hit.match}" in {hit.field}: do not use this word; '
                "use plain work-related wording."
            )
    lines.extend(rule_retry_lines(rule_hits))
    return (
        "\n\nYour previous output broke these rules:\n"
        + "\n".join(lines)
        + "\nRewrite the report to fix them and keep everything else the same."
    )


def validate_narrative_keys(
    narrative: ReportNarrative,
    assessment_scores: list[dict[str, Any]] | None,
) -> None:
    """Ensure assessment and capability keys match the prompt contract.

    Args:
        narrative: Validated Gemini synthesis.
        assessment_scores: Server-computed score table sent to Gemini.

    Raises:
        JdScoringUnavailable: When keys are unexpected or missing.
    """
    expected = {str(row["assessment_key"]) for row in assessment_scores or []}
    got = {item.assessment_key.strip() for item in narrative.competency_breakdown}
    if expected:
        unexpected = got - expected
        if unexpected:
            # E.g. a Not started module on an Incomplete report. The report
            # only reads prose for released keys, so drop the stray entries
            # instead of failing the whole synthesis (and burning one of the
            # candidate's capped attempts on a retry that may repeat it).
            logger.warning(
                "report_synthesis_dropped_unexpected_keys keys=%s", sorted(unexpected)
            )
            narrative.competency_breakdown = [
                item
                for item in narrative.competency_breakdown
                if item.assessment_key.strip() in expected
            ]
            got -= unexpected
        missing = expected - got
        if missing:
            logger.warning(
                "report_synthesis_missing_summaries keys=%s", sorted(missing)
            )
    bad_caps = [
        item.capability_key
        for item in [*narrative.priority_coverage, *narrative.role_alignment]
        if item.capability_key not in CAPABILITY_KEYS
    ]
    if bad_caps:
        raise JdScoringUnavailable(
            f"report_synthesis_invalid_capability_keys: {sorted(set(bad_caps))}"
        )
    psychometric = {"Cognitive", "Personality", "Behavioral"}
    expected_categories = {
        str(row.get("category")) for row in assessment_scores or []
    } & psychometric
    missing_categories = expected_categories - set(narrative.summaries_by_category())
    if missing_categories:
        logger.warning(
            "report_synthesis_missing_category_summaries categories=%s",
            sorted(missing_categories),
        )


def assessed_capabilities(assessment_scores: list[dict[str, Any]] | None) -> set[str]:
    """Capability keys informed by at least one result in ``assessment_scores``.

    Args:
        assessment_scores: Server-computed score table sent to Gemini.

    Returns:
        Keys from the v6 CAPABILITIES table with a primary or supporting result.
    """
    instruments = {
        str(row.get("instrument") or "") for row in assessment_scores or []
    }
    return {key for key, sources in CAPABILITY_SOURCES.items() if sources & instruments}


def _tier_problems(
    narrative: ReportNarrative,
    report_tier: ReportTier,
    assessment_scores: list[dict[str, Any]] | None,
) -> tuple[list[str], list[str]]:
    """Run the v6 tier checks (section 5) without changing the narrative.

    Returns:
        ``(problems, flag_mismatches)``: every failed check, and the subset that
        are only wrong ``assessed`` flags (capability keys).
    """
    problems: list[str] = []
    assessed = assessed_capabilities(assessment_scores)
    coverage = narrative.priority_coverage

    bad_keys = [
        item.capability_key
        for item in [*coverage, *narrative.role_alignment]
        if item.capability_key not in CAPABILITY_KEYS
    ]
    if bad_keys:
        problems.append(f"invalid_capability_keys={sorted(set(bad_keys))}")
    flag_mismatches = sorted(
        {
            item.capability_key
            for item in coverage
            if item.assessed != (item.capability_key in assessed)
        }
    )
    if flag_mismatches:
        problems.append(f"assessed_flag_mismatch={flag_mismatches}")

    def _count(name: str, value: list[Any], low: int, high: int) -> None:
        if not low <= len(value) <= high:
            problems.append(f"{name}_count={len(value)} expected {low}-{high}")

    interviews = narrative.interview_focus_areas
    if report_tier == "essentials":
        if narrative.role_alignment:
            problems.append("role_alignment must be empty on essentials")
        if narrative.work_environment_notes:
            problems.append("work_environment_notes must be empty on essentials")
        if narrative.support_suggestions:
            problems.append("support_suggestions must be empty on essentials")
        _count("strengths", narrative.strengths, 2, 4)
        _count("areas_to_explore", narrative.areas_to_explore, 2, 4)
        _count("interview_focus_areas", interviews, 3, 5)
        linked = [f"{item.linked_to} {item.why}".casefold() for item in interviews]
        for item in coverage:
            if item.importance != "critical" or item.capability_key in assessed:
                continue
            label = CAPABILITY_LABELS.get(item.capability_key, item.capability_label)
            if not any(label.casefold() in text for text in linked):
                problems.append(f"untested_critical_without_interview={item.capability_key}")
    else:
        _count("work_environment_notes", narrative.work_environment_notes, 2, 4)
        _count("support_suggestions", narrative.support_suggestions, 0, 3)
        _count("strengths", narrative.strengths, 3, 6)
        _count("areas_to_explore", narrative.areas_to_explore, 3, 6)
        _count("interview_focus_areas", interviews, 4, 6)
        coverage_keys = sorted(item.capability_key for item in coverage)
        alignment_keys = sorted(item.capability_key for item in narrative.role_alignment)
        if coverage_keys != alignment_keys:
            problems.append(
                "role_alignment must have one row per priority "
                f"(coverage={coverage_keys}, alignment={alignment_keys})"
            )
    return problems, flag_mismatches


def validate_tier(
    narrative: ReportNarrative,
    report_tier: ReportTier,
    assessment_scores: list[dict[str, Any]] | None,
) -> None:
    """Raise when the narrative breaks a v6 tier check (treated as a schema failure).

    Args:
        narrative: Validated Gemini synthesis.
        report_tier: ``essentials`` or ``full``.
        assessment_scores: Server-computed score table sent to Gemini.

    Raises:
        JdScoringUnavailable: When any tier check fails.
    """
    problems, _ = _tier_problems(narrative, report_tier, assessment_scores)
    if problems:
        raise JdScoringUnavailable(f"report_synthesis_tier_check_failed: {'; '.join(problems)}")


def correct_assessed_flags(
    narrative: ReportNarrative,
    assessment_scores: list[dict[str, Any]] | None,
) -> None:
    """Set each ``assessed`` flag from the mapping table (code is authoritative).

    Args:
        narrative: Synthesis to correct in place.
        assessment_scores: Server-computed score table sent to Gemini.
    """
    assessed = assessed_capabilities(assessment_scores)
    for item in narrative.priority_coverage:
        item.assessed = item.capability_key in assessed


def normalize_subscale_notes(
    narrative: ReportNarrative,
    report_tier: ReportTier,
    assessment_scores: list[dict[str, Any]] | None,
) -> None:
    """Drop CogniCheck subscale notes; keep at most two per assessment on essentials.

    Args:
        narrative: Synthesis to trim in place.
        report_tier: ``essentials`` or ``full``.
        assessment_scores: Server-computed score table sent to Gemini.
    """
    instrument_by_key = {
        str(row.get("assessment_key")): str(row.get("instrument") or "")
        for row in assessment_scores or []
    }
    for item in narrative.competency_breakdown:
        if instrument_by_key.get(item.assessment_key.strip()) == "cognicheck":
            item.subscale_notes = []
        elif report_tier == "essentials":
            item.subscale_notes = item.subscale_notes[:2]


def normalize_interview_focus(narrative: ReportNarrative) -> None:
    """Drop interview items that repeat an earlier topic (v6: no two items on one topic).

    Runs before the tier count check, so too few items left triggers the
    normal retry.

    Args:
        narrative: Synthesis to de-duplicate in place.
    """
    seen: set[str] = set()
    kept = []
    for item in narrative.interview_focus_areas:
        topic = " ".join(item.topic.casefold().split())
        if topic in seen:
            logger.warning("report_synthesis_duplicate_interview_topic topic=%s", item.topic)
            continue
        seen.add(topic)
        kept.append(item)
    narrative.interview_focus_areas = kept


def apply_stored_corrections(
    narrative: ReportNarrative,
    *,
    assessment_scores: list[dict[str, Any]] | None,
    report_tier: ReportTier,
    job_description: str = "",
) -> ReportNarrative:
    """Apply the code-side v6 corrections to a narrative read from storage.

    Reports saved before a check existed get it on the next read, without a
    new Gemini call. Schema validators (interview order, "Look for" strip)
    already ran in ``model_validate``. Logged at INFO so page loads stay quiet.

    Args:
        narrative: Narrative just validated from ``candidate_evaluations``.
        assessment_scores: ``prompt_assessments`` for the report's outcomes.
        report_tier: ``essentials`` or ``full``.
        job_description: HR text, for the rule-check skips.

    Returns:
        The same narrative, corrected in place.
    """
    normalize_interview_focus(narrative)
    correct_alignment_labels(narrative, assessment_scores, log_level=logging.INFO)
    apply_rule_fallbacks(
        narrative, report_tier, job_description=job_description, log_level=logging.INFO
    )
    return narrative


_ANSWER_KEY_FIELDS = frozenset({"correct_answer", "is_correct"})
# benchmark_rubric is intentional JD context for Gemini, not a leaked MCQ key.


def assert_no_answer_key_fields(obj: Any) -> None:
    """Reject leaked key *fields*, not the substrings in candidate prose or code."""
    if isinstance(obj, dict):
        leaked = _ANSWER_KEY_FIELDS.intersection(obj)
        if leaked:
            raise RuntimeError(f"JD evidence leaked answer keys: {sorted(leaked)}")
        for value in obj.values():
            assert_no_answer_key_fields(value)
    elif isinstance(obj, list):
        for item in obj:
            assert_no_answer_key_fields(item)


def _parse_and_validate(
    raw: str,
    assessment_scores: list[dict[str, Any]] | None,
    report_tier: ReportTier = "full",
    *,
    final: bool = False,
) -> ReportNarrative:
    """Parse Gemini JSON and validate keys, tier rules and subscale notes.

    Word checks run separately so hard/watch retries can reuse a valid parse.

    Args:
        raw: Model completion text.
        assessment_scores: Server-computed score table sent to Gemini.
        report_tier: ``essentials`` or ``full``.
        final: Last schema attempt. Wrong ``assessed`` flags and alignment
            labels more generous than v6 allows are then corrected in code
            instead of failing the report, because code knows which
            assessments were completed and what they show.

    Returns:
        Validated narrative (wording not yet checked).
    """
    narrative = parse_evaluation_json(raw)
    validate_narrative_keys(narrative, assessment_scores)
    normalize_subscale_notes(narrative, report_tier, assessment_scores)
    normalize_interview_focus(narrative)
    if final:
        correct_alignment_labels(narrative, assessment_scores)
    problems, mismatches = _tier_problems(narrative, report_tier, assessment_scores)
    if problems and final and mismatches:
        logger.warning(
            "report_synthesis_assessed_flags_corrected capabilities=%s", mismatches
        )
        correct_assessed_flags(narrative, assessment_scores)
        problems, _ = _tier_problems(narrative, report_tier, assessment_scores)
    generous = alignment_problems(narrative, assessment_scores)
    if generous:
        problems.append(
            "alignment_too_generous="
            + ",".join(f"{key}:{old}->{new}" for key, (old, new) in sorted(generous.items()))
        )
    if problems:
        raise JdScoringUnavailable(
            f"report_synthesis_tier_check_failed: {'; '.join(problems)}"
        )
    return narrative


def _complete_once(
    completer: CompleteFn, prompt: str
) -> tuple[str, str, dict[str, Any] | None]:
    """Run one completion and extract model/usage metadata.

    Args:
        completer: Gemini completer or test stub.
        prompt: Full user prompt for this attempt.

    Returns:
        Raw text, serving model id, and optional usage dict.
    """
    raw = completer(prompt)
    model = getattr(raw, "model", None) or settings.GEMINI_MODEL
    raw_usage = getattr(raw, "usage", None)
    usage = raw_usage if isinstance(raw_usage, dict) else None
    return str(raw), model, usage


def score_against_jd_with_model(
    *,
    job_description: str,
    candidate_name: str,
    package_title: str,
    evidence: list[dict[str, Any]],
    assessment_scores: list[dict[str, Any]] | None = None,
    target_role: str = "",
    report_tier: ReportTier = "full",
    complete: CompleteFn | None = None,
) -> tuple[ReportNarrative, str, dict[str, Any] | None]:
    """Generate the report synthesis and report which model produced it.

    Follows v6 section 9. A parse, key or tier-check failure retries once.
    Wording and v6 rules are then checked together, and every hit is sent
    back in ONE combined rewrite (at most three completions per run). What
    is still there after it is settled in code:

    - Hard-list word or flagged interview question: ``HeldForReviewError``.
    - Watch-list word (skipped when the job description uses it): the report
      is accepted and the match logged.
    - Clear v6 rule breaks (``v6_rule_check``): code fixes what it safely can
      and the rest is accepted and logged.

    A held narrative keeps its text and lists the affected sections in
    ``held_sections``; renderers print the placeholder there.

    Args:
        job_description: JD text (or synthesized role brief).
        candidate_name: Candidate display name.
        package_title: Package title for context.
        evidence: Output of ``build_evidence``.
        assessment_scores: Output of ``prompt_assessments`` (server-computed).
        target_role: Role the candidate is assessed for.
        report_tier: ``essentials`` (Plan A) or ``full`` (Plans B and C).
        complete: Optional completion stub (tests).

    Returns:
        Parsed synthesis, serving model name, and optional usage/cost dict.

    Raises:
        HeldForReviewError: Hard-list word or flagged question after retries.
        JdScoringUnavailable: Persistent parse/key/tier/provider failure.
    """
    assert_no_answer_key_fields(evidence)
    base_prompt = build_user_prompt(
        report_tier=report_tier,
        target_role=target_role,
        job_description=job_description,
        candidate_name=candidate_name,
        package_title=package_title,
        assessment_scores_json=json.dumps(assessment_scores or [], ensure_ascii=False),
        evidence_json=json.dumps(evidence, ensure_ascii=False, default=str),
    )
    completer = complete or complete_with_gemini
    last_error: Exception | None = None
    model = settings.GEMINI_MODEL
    usage: dict[str, Any] | None = None
    narrative: ReportNarrative | None = None

    for attempt in range(2):
        try:
            raw, model, usage = _complete_once(completer, base_prompt)
            narrative = _parse_and_validate(
                raw, assessment_scores, report_tier, final=attempt == 1
            )
            last_error = None
            break
        except (ValidationError, JdScoringUnavailable, json.JSONDecodeError) as exc:
            last_error = exc
            logger.warning(
                "report_synthesis_attempt_failed attempt=%s error=%s",
                attempt + 1,
                exc,
            )
    if narrative is None:
        assert last_error is not None
        if isinstance(last_error, ValidationError):
            raise JdScoringUnavailable(
                f"invalid_synthesis_json: {last_error}"
            ) from last_error
        raise last_error

    word_hits, rule_hits = _collect_issues(narrative, job_description)
    corrections = 0
    while (word_hits or rule_hits) and corrections < _CORRECTION_RETRIES:
        corrections += 1
        try:
            raw, model, usage = _complete_once(
                completer, base_prompt + _correction_suffix(word_hits, rule_hits)
            )
            narrative = _parse_and_validate(
                raw, assessment_scores, report_tier, final=True
            )
        except (
            ValidationError,
            JdScoringUnavailable,
            json.JSONDecodeError,
        ) as exc:
            # Keep the previous valid narrative (and its hits); the failed
            # rewrite still uses up the correction budget.
            logger.warning(
                "report_synthesis_attempt_failed retry=%s severity=combined error=%s",
                corrections,
                exc,
            )
            break
        word_hits, rule_hits = _collect_issues(narrative, job_description)

    blocking = [hit for hit in word_hits if hit.severity in ("hard", "question")]
    if blocking:
        apply_rule_fallbacks(narrative, report_tier, job_description=job_description)
        held = narrative.model_copy(
            update={"held_sections": held_sections_for(blocking)}
        )
        raise HeldForReviewError(held, blocking, model=model, usage=usage)
    for hit in word_hits:
        # A watch-list word never blocks a report (v6 section 5).
        logger.warning(
            "report_synthesis_watch_word_accepted field=%s match=%s context=%s",
            hit.field,
            hit.match,
            hit.context,
        )
    if rule_hits:
        apply_rule_fallbacks(narrative, report_tier, job_description=job_description)
    return narrative, model, usage


def score_against_jd(
    *,
    job_description: str,
    candidate_name: str,
    package_title: str,
    evidence: list[dict[str, Any]],
    assessment_scores: list[dict[str, Any]] | None = None,
    target_role: str = "",
    report_tier: ReportTier = "full",
    complete: CompleteFn | None = None,
) -> ReportNarrative:
    """Generate the report synthesis.

    Args:
        job_description: JD text (or synthesized role brief).
        candidate_name: Candidate display name.
        package_title: Package title for context.
        evidence: Output of ``build_evidence``.
        assessment_scores: Output of ``prompt_assessments`` (server-computed).
        target_role: Role the candidate is assessed for.
        report_tier: ``essentials`` or ``full``.
        complete: Optional completion stub (tests).

    Returns:
        Parsed synthesis.
    """
    synthesis, _model, _usage = score_against_jd_with_model(
        job_description=job_description,
        candidate_name=candidate_name,
        package_title=package_title,
        evidence=evidence,
        assessment_scores=assessment_scores,
        target_role=target_role,
        report_tier=report_tier,
        complete=complete,
    )
    return synthesis


class JdScoringService:
    @staticmethod
    async def read_cached(
        session: AsyncSession,
        *,
        candidate: Candidate,
        package: Package | None,
        outcomes: list[ModuleOutcome],
        now: datetime | None = None,
    ) -> CachedSynthesis:
        """Look up the stored synthesis without ever calling Gemini.

        Report views use this so page loads stay database-only; generation
        happens in ``app.services.background.refresh_report_synthesis``.

        Args:
            session: Async SQLAlchemy session.
            candidate: Candidate being reported on.
            package: Candidate's package (role / JD source).
            outcomes: Module outcomes the report is rendering.
            now: Clock override retained for callers. Retry throttling is
                ``claim_report_refresh``, not this lookup.

        Returns:
            The cache state and whether a background refresh should be queued.
        """
        jd = resolve_job_description(package)
        if not jd or not outcomes:
            return CachedSynthesis(None, "skipped", needs_refresh=False)

        digest = synthesis_cache_key(jd, outcomes, report_tier_for_package(package))
        row = (
            await session.execute(
                select(CandidateEvaluation).where(
                    CandidateEvaluation.candidate_id == candidate.id
                )
            )
        ).scalars().first()
        if row is None:
            return CachedSynthesis(None, "missing", needs_refresh=True)
        if row.jd_hash != digest:
            return CachedSynthesis(None, "stale", needs_refresh=True)
        if evaluation_is_readable(row):
            try:
                narrative = ReportNarrative.model_validate(row.payload)
            except ValidationError:
                logger.warning("jd_scoring_cache_invalid candidate_id=%s", candidate.id)
                return CachedSynthesis(None, "stale", needs_refresh=True)
            apply_stored_corrections(
                narrative,
                assessment_scores=prompt_assessments(outcomes),
                report_tier=report_tier_for_package(package),
                job_description=jd,
            )
            status = getattr(row, "status", None) or EVAL_STATUS_OK
            if status == EVAL_STATUS_HELD:
                # Do not auto-retry held reports on reopen; only regenerate when
                # the cache key changes (prompt version, JD, or scores).
                return CachedSynthesis(narrative, "held_for_review", needs_refresh=False)
            return CachedSynthesis(narrative, "ok", needs_refresh=False)

        # Opening a failed report must re-queue synthesis. Poll frequency is
        # limited by ``claim_report_refresh``, not by leaving needs_refresh false.
        return CachedSynthesis(None, "failed", needs_refresh=True)

    @staticmethod
    async def current_input_digest(
        session: AsyncSession, *, candidate: Candidate
    ) -> str | None:
        """Synthesis cache key for the candidate's *current* inputs (no Gemini).

        ``refresh_report_synthesis`` compares this before and after a run: a
        different digest means scores / JD changed while it ran (and any refresh
        requested meanwhile was deduped), so another pass is needed (P2-03).

        Args:
            session: Async SQLAlchemy session.
            candidate: Candidate being reported on.

        Returns:
            The digest, or None when there is no JD or no completed module.
        """
        package = (
            await session.execute(select(Package).where(Package.id == candidate.package_id))
        ).scalars().first()
        jd = resolve_job_description(package)
        if not jd:
            return None
        assessments = list(
            (
                await session.execute(
                    select(Assessment)
                    .where(Assessment.package_id == candidate.package_id)
                    .order_by(Assessment.position)
                )
            ).scalars().all()
        )
        progresses = list(
            (
                await session.execute(
                    select(CandidateProgress).where(
                        CandidateProgress.candidate_id == candidate.id
                    )
                )
            ).scalars().all()
        )
        responses = list(
            (
                await session.execute(
                    select(CandidateResponse).where(
                        CandidateResponse.candidate_id == candidate.id
                    )
                )
            ).scalars().all()
        )
        catalog = await load_catalog_categories(session, assessments)
        outcomes = build_module_outcomes(
            assessments,
            progresses,
            responses,
            catalog,
            package_closed=package_deadline_passed(package),
        )
        if not outcomes:
            return None
        return synthesis_cache_key(jd, outcomes, report_tier_for_package(package))

    @staticmethod
    async def get_or_evaluate(
        session: AsyncSession,
        *,
        candidate: Candidate,
        package: Package | None,
        assessments: list[Assessment],
        progresses: list[CandidateProgress],
        responses: list[CandidateResponse],
        outcomes: list[ModuleOutcome] | None = None,
        complete: CompleteFn | None = None,
    ) -> tuple[ReportNarrative | None, str]:
        """Return the cached or freshly generated report synthesis.

        Status is one of: cached, generated, skipped, failed, held_for_review,
        capped, generating. ``generating`` means another process holds the
        per-candidate run lock; nothing is claimed or called. A claimed
        attempt that never gets a completion back is refunded.
        Failures never raise to the report download path; they are persisted as
        ``status='failed'`` rows (with ``last_error``) so HR and ops can see
        them, and retried on the next call after cooldown. Hard-list wording
        after retries is persisted as ``held_for_review`` with the payload kept
        and does not auto-retry on reopen.

        Args:
            session: Async SQLAlchemy session.
            candidate: Candidate being scored.
            package: Candidate's package (role / JD source).
            assessments: Package assessments.
            progresses: Candidate progress rows.
            responses: Candidate response rows.
            outcomes: Pre-computed module outcomes (computed when omitted).
            complete: Optional completion stub (tests).

        Returns:
            ``(synthesis | None, status)``.
        """
        jd = resolve_job_description(package)
        if not jd:
            logger.info("jd_scoring_skipped_no_role candidate_id=%s", candidate.id)
            return None, "skipped"

        if outcomes is None:
            catalog = await load_catalog_categories(session, assessments)
            outcomes = build_module_outcomes(
                assessments,
                progresses,
                responses,
                catalog,
                package_closed=package_deadline_passed(package),
            )
        if not outcomes:
            logger.info("jd_scoring_skipped_no_completed candidate_id=%s", candidate.id)
            return None, "skipped"
        report_tier = report_tier_for_package(package)
        digest = synthesis_cache_key(jd, outcomes, report_tier)
        cached = await JdScoringService._read_readable(session, candidate.id, digest)
        if cached is not None:
            return cached

        # Snapshot scalars BEFORE releasing the caller's transaction.
        # ``rollback()`` expires ORM attributes even with expire_on_commit=False;
        # reading candidate.id / corporate_id / package_id afterwards would
        # trigger an implicit lazy reload and raise MissingGreenlet.
        candidate_id = candidate.id
        corporate_id = candidate.corporate_id
        package_id = candidate.package_id
        candidate_name = candidate.full_name
        package_title = package.title if package else ""
        target_role = (getattr(package, "target_role", None) or "") if package else ""
        evidence = build_evidence(
            assessments,
            progresses,
            responses,
            withheld=[o.id for o in outcomes if not o.scores_released],
        )
        assessment_scores = prompt_assessments(outcomes)

        # One run per candidate across every process; a second caller neither
        # claims an attempt nor calls Gemini.
        lock_token = await acquire_synthesis_run_lock(candidate_id)
        if lock_token is None:
            logger.info("report_synthesis_run_locked candidate_id=%s", candidate_id)
            return None, "generating"

        claimed = False
        counter = _CompletionCounter(complete or complete_with_gemini)
        run_started: float | None = None
        try:
            # The lock holder before us may have just persisted this digest.
            cached = await JdScoringService._read_readable(
                session, candidate_id, digest, refresh=True
            )
            if cached is not None:
                return cached

            try:
                await JdScoringService.claim_synthesis_attempt(session, candidate_id)
                claimed = True
            except SynthesisCapExceeded as exc:
                logger.warning(
                    "report_synthesis_cap_exceeded candidate_id=%s attempts=%s",
                    candidate_id,
                    getattr(candidate, "synthesis_attempt_count", None),
                )
                await JdScoringService._record_failure(
                    candidate_id,
                    corporate_id,
                    package_id,
                    digest,
                    str(exc),
                )
                return None, "capped"
            except Exception as exc:
                # Claim must never raise into the report/submit path.
                logger.exception(
                    "report_synthesis_claim_failed",
                    extra={"candidate_id": str(candidate_id)},
                )
                await JdScoringService._record_failure(
                    candidate_id,
                    corporate_id,
                    package_id,
                    digest,
                    _exception_text(exc),
                )
                return None, "failed"

            # Do not hold an open Supabase/pooler transaction across Gemini
            # (often 40–60s with retries); idle-in-transaction kills the socket.
            await JdScoringService._release_read_transaction(session)

            deadline = synthesis_deadline_seconds()
            run_started = time.perf_counter()
            try:
                evaluation, model, usage = await asyncio.wait_for(
                    run_gemini_call(
                        score_against_jd_with_model,
                        job_description=jd,
                        candidate_name=candidate_name,
                        package_title=package_title,
                        evidence=evidence,
                        assessment_scores=assessment_scores,
                        target_role=target_role,
                        report_tier=report_tier,
                        complete=counter,
                    ),
                    timeout=deadline,
                )
            except asyncio.TimeoutError as exc:
                logger.exception(
                    "report_synthesis_failed",
                    extra={"candidate_id": str(candidate_id)},
                )
                message = _exception_text(exc)
                if message == type(exc).__name__:
                    message = f"{message}: timeout after {deadline:.0f}s"
                await JdScoringService._record_failure(
                    candidate_id,
                    corporate_id,
                    package_id,
                    digest,
                    message,
                )
                return None, "failed"
            except HeldForReviewError as exc:
                hit = exc.details[0] if exc.details else None
                # Alerts the MindQ team (error-level log); the report shows the
                # rest of the narrative with placeholders in the held sections.
                logger.error(
                    "report_synthesis_held_for_review candidate_id=%s error=%s "
                    "sections=%s field=%s match=%s context=%s",
                    candidate_id,
                    exc,
                    exc.narrative.held_sections,
                    getattr(hit, "field", None),
                    getattr(hit, "match", None),
                    getattr(hit, "context", None),
                )
                await JdScoringService._record_held(
                    candidate_id,
                    corporate_id,
                    package_id,
                    digest,
                    exc.narrative,
                    model=exc.model or settings.GEMINI_MODEL,
                    usage=exc.usage,
                    error=str(exc),
                )
                return exc.narrative, "held_for_review"
            except Exception as exc:
                # Fail-soft for submit/report; the provider error is logged and
                # persisted. Never log candidate PII—only the candidate id.
                logger.exception(
                    "report_synthesis_failed",
                    extra={"candidate_id": str(candidate_id)},
                )
                await JdScoringService._record_failure(
                    candidate_id,
                    corporate_id,
                    package_id,
                    digest,
                    _exception_text(exc),
                )
                return None, "failed"

            await JdScoringService._persist_ok(
                candidate_id,
                corporate_id,
                package_id,
                digest,
                evaluation,
                model=model,
                usage=usage,
            )
            logger.info(
                "jd_scoring_generated candidate_id=%s model=%s assessments=%s "
                "prompt_tokens=%s output_tokens=%s estimated_cost_usd=%s",
                candidate_id,
                model,
                len(evaluation.competency_breakdown),
                (usage or {}).get("prompt_tokens"),
                (usage or {}).get("candidates_tokens"),
                (usage or {}).get("estimated_cost_usd"),
            )
            return evaluation, "generated"
        except asyncio.CancelledError:
            # Worker shutdown / job cancellation. The finally block refunds an
            # attempt that never got a completion back; then propagate.
            logger.warning(
                "report_synthesis_cancelled candidate_id=%s completions=%s",
                candidate_id,
                counter.returned,
            )
            raise
        finally:
            if run_started is not None:
                logger.info(
                    "report_synthesis_run_done candidate_id=%s attempts=%s completions=%s "
                    "duration_ms=%s",
                    candidate_id,
                    counter.calls,
                    counter.returned,
                    int((time.perf_counter() - run_started) * 1000),
                )
            if claimed and counter.returned == 0:
                # Nothing came back from the provider: this run cost nothing
                # and must not spend the candidate's budget.
                await asyncio.shield(
                    JdScoringService.refund_synthesis_attempt(candidate_id)
                )
            await asyncio.shield(release_synthesis_run_lock(candidate_id, lock_token))

    @staticmethod
    async def _read_readable(
        session: AsyncSession,
        candidate_id: UUID,
        digest: str,
        *,
        refresh: bool = False,
    ) -> tuple[ReportNarrative, str] | None:
        """Return the stored narrative for ``digest`` when it is readable.

        Args:
            session: Async SQLAlchemy session.
            candidate_id: Candidate being scored.
            digest: Synthesis cache key for the current inputs.
            refresh: Bypass the session identity map (re-read after taking the
                run lock, when another process may have just written the row).

        Returns:
            ``(narrative, "cached" | "held_for_review")`` or ``None``.
        """
        stmt = select(CandidateEvaluation).where(
            CandidateEvaluation.candidate_id == candidate_id
        )
        if refresh:
            stmt = stmt.execution_options(populate_existing=True)
        existing = (await session.execute(stmt)).scalars().first()
        if not (existing and existing.jd_hash == digest and evaluation_is_readable(existing)):
            return None
        try:
            narrative = ReportNarrative.model_validate(existing.payload)
        except ValidationError:
            logger.warning("jd_scoring_cache_invalid candidate_id=%s", candidate_id)
            return None
        status = getattr(existing, "status", None) or EVAL_STATUS_OK
        if status == EVAL_STATUS_HELD:
            return narrative, "held_for_review"
        return narrative, "cached"

    @staticmethod
    async def refund_synthesis_attempt(candidate_id: UUID) -> None:
        """Give back one claimed synthesis slot. Never raises.

        Called only for an attempt this run claimed itself and that never got
        a completion back from the provider (cancelled, failed before or
        while calling, provider unreachable).

        Args:
            candidate_id: Candidate whose claimed slot to return.
        """
        try:
            async with SessionLocal() as session:
                await session.execute(
                    update(Candidate)
                    .where(Candidate.id == candidate_id)
                    .values(
                        synthesis_attempt_count=func.greatest(
                            Candidate.synthesis_attempt_count - 1, 0
                        )
                    )
                )
                await session.commit()
            logger.info("report_synthesis_attempt_refunded candidate_id=%s", candidate_id)
        except Exception:
            logger.exception(
                "report_synthesis_refund_failed candidate_id=%s", candidate_id
            )

    @staticmethod
    async def claim_synthesis_attempt(
        session: AsyncSession,
        candidate_id: UUID,
        *,
        max_attempts: int = MAX_CANDIDATE_SYNTHESIS_ATTEMPTS,
    ) -> int:
        """Atomically reserve one synthesis run slot for ``candidate_id``.

        Increments ``candidates.synthesis_attempt_count`` only when it is still
        below ``max_attempts``. In-run Gemini 429/503 retries do not call this.

        Args:
            session: Async DB session (must still be open).
            candidate_id: Candidate about to enter a Gemini synthesis run.
            max_attempts: Lifetime run cap (``MAX_CANDIDATE_SYNTHESIS_ATTEMPTS``).

        Returns:
            The new attempt count after a successful claim.

        Raises:
            SynthesisCapExceeded: The candidate has already used all slots.
        """
        stmt = (
            update(Candidate)
            .where(
                Candidate.id == candidate_id,
                Candidate.synthesis_attempt_count < int(max_attempts),
            )
            .values(
                synthesis_attempt_count=Candidate.synthesis_attempt_count + 1,
            )
            .returning(Candidate.synthesis_attempt_count)
        )
        new_count = (await session.execute(stmt)).scalar_one_or_none()
        if new_count is None:
            raise SynthesisCapExceeded()
        await session.commit()
        return int(new_count)

    @staticmethod
    async def _release_read_transaction(session: AsyncSession) -> None:
        """End any open DB transaction before awaiting a long external call.

        Args:
            session: Caller session that may still hold an idle-in-transaction
                connection after the cache / input reads.
        """
        try:
            await session.rollback()
        except Exception:
            logger.warning(
                "jd_scoring_release_read_txn_failed",
                exc_info=True,
            )

    @staticmethod
    async def _load_evaluation(
        session: AsyncSession, candidate_id: UUID
    ) -> CandidateEvaluation | None:
        """Fetch the candidate's evaluation row on a short-lived write session.

        Args:
            session: Write session.
            candidate_id: Candidate whose evaluation to load.

        Returns:
            Existing ``CandidateEvaluation`` or ``None``.
        """
        return (
            await session.execute(
                select(CandidateEvaluation).where(
                    CandidateEvaluation.candidate_id == candidate_id
                )
            )
        ).scalars().first()

    @staticmethod
    async def _persist_ok(
        candidate_id: UUID,
        corporate_id: UUID,
        package_id: UUID,
        digest: str,
        evaluation: ReportNarrative,
        *,
        model: str,
        usage: dict[str, Any] | None,
    ) -> None:
        """Persist a successful synthesis on a fresh short-lived DB session.

        Args:
            candidate_id: Candidate being scored (primitive; not an ORM attr).
            corporate_id: Tenant id (primitive snapshot from before release).
            package_id: Package id (primitive snapshot from before release).
            digest: Cache key for this attempt.
            evaluation: Validated narrative payload.
            model: Serving model id.
            usage: Optional token/cost dict from the provider.
        """
        payload = evaluation.model_dump()
        now = datetime.now(timezone.utc)
        async with SessionLocal() as session:
            existing = await JdScoringService._load_evaluation(session, candidate_id)
            if existing:
                existing.jd_hash = digest
                existing.model = model
                existing.overall_fit = None
                existing.payload = payload
                existing.usage = usage
                existing.status = EVAL_STATUS_OK
                existing.last_error = None
                existing.generated_at = now
            else:
                session.add(
                    CandidateEvaluation(
                        corporate_id=corporate_id,
                        candidate_id=candidate_id,
                        package_id=package_id,
                        jd_hash=digest,
                        model=model,
                        overall_fit=None,
                        payload=payload,
                        usage=usage,
                        status=EVAL_STATUS_OK,
                        last_error=None,
                        generated_at=now,
                    )
                )
            await session.commit()

    @staticmethod
    async def _record_failure(
        candidate_id: UUID,
        corporate_id: UUID,
        package_id: UUID,
        digest: str,
        error: str,
    ) -> None:
        """Persist a ``failed`` evaluation row without raising into the caller.

        A failed row clears any payload scored against a different JD so readers
        never show a stale fit next to a failure. Uses a fresh short-lived
        session so the write never depends on the pre-Gemini read connection.

        Args:
            candidate_id: Candidate being scored (primitive; not an ORM attr).
            corporate_id: Tenant id (primitive snapshot from before release).
            package_id: Package id (primitive snapshot from before release).
            digest: Hash of the JD the attempt used.
            error: Human-readable failure reason.
        """
        message = error[:_ERROR_MAX_CHARS]
        now = datetime.now(timezone.utc)
        try:
            async with SessionLocal() as session:
                existing = await JdScoringService._load_evaluation(session, candidate_id)
                if existing:
                    existing.jd_hash = digest
                    existing.model = settings.GEMINI_MODEL
                    existing.overall_fit = None
                    existing.payload = {}
                    existing.usage = None
                    existing.status = EVAL_STATUS_FAILED
                    existing.last_error = message
                    existing.generated_at = now
                else:
                    session.add(
                        CandidateEvaluation(
                            corporate_id=corporate_id,
                            candidate_id=candidate_id,
                            package_id=package_id,
                            jd_hash=digest,
                            model=settings.GEMINI_MODEL,
                            overall_fit=None,
                            payload={},
                            usage=None,
                            status=EVAL_STATUS_FAILED,
                            last_error=message,
                            generated_at=now,
                        )
                    )
                try:
                    await session.commit()
                except Exception:
                    await session.rollback()
                    raise
        except Exception:
            logger.exception(
                "jd_scoring_failure_record_failed candidate_id=%s", candidate_id
            )

    @staticmethod
    async def _record_held(
        candidate_id: UUID,
        corporate_id: UUID,
        package_id: UUID,
        digest: str,
        narrative: ReportNarrative,
        *,
        model: str,
        usage: dict[str, Any] | None,
        error: str,
    ) -> None:
        """Persist a held-for-review synthesis with payload kept.

        Args:
            candidate_id: Candidate being scored (primitive; not an ORM attr).
            corporate_id: Tenant id (primitive snapshot from before release).
            package_id: Package id (primitive snapshot from before release).
            digest: Cache key for this attempt.
            narrative: Narrative with placeholder executive summary.
            model: Serving model id.
            usage: Optional token/cost dict from the last attempt.
            error: Human-readable hold reason.
        """
        message = error[:_ERROR_MAX_CHARS]
        payload = narrative.model_dump()
        now = datetime.now(timezone.utc)
        try:
            async with SessionLocal() as session:
                existing = await JdScoringService._load_evaluation(session, candidate_id)
                if existing:
                    existing.jd_hash = digest
                    existing.model = model
                    existing.overall_fit = None
                    existing.payload = payload
                    existing.usage = usage
                    existing.status = EVAL_STATUS_HELD
                    existing.last_error = message
                    existing.generated_at = now
                else:
                    session.add(
                        CandidateEvaluation(
                            corporate_id=corporate_id,
                            candidate_id=candidate_id,
                            package_id=package_id,
                            jd_hash=digest,
                            model=model,
                            overall_fit=None,
                            payload=payload,
                            usage=usage,
                            status=EVAL_STATUS_HELD,
                            last_error=message,
                            generated_at=now,
                        )
                    )
                try:
                    await session.commit()
                except Exception:
                    await session.rollback()
                    raise
        except Exception:
            logger.exception(
                "jd_scoring_held_record_failed candidate_id=%s", candidate_id
            )
