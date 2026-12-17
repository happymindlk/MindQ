"""Narrow checks for clear breaks of prompt v6 writing rules.

Each check only matches wording that v6 rules out in so many words, so a
valid report never triggers a retry:

- ``raw_score``: a number in role_alignment evidence ("evidence: ... without
  raw scores beyond band wording", v6 section 5). Only that field is checked;
  performance_summary may reference the display_score.
- ``certainty``: "demonstrates" / "demonstrated", or "the candidate" / "they"
  followed by "will" or "maintains" (core rule 2 names "demonstrates
  exceptional", "maintains" and "will").
- ``fit_wording``: saying the candidate fits or suits the role (core rule 3).
- ``data_quality_area``: a data-quality point inside areas_to_explore ("Leave
  data-quality points to reliability_notes", v6 section 5).

A word that the job description itself uses is skipped (same as the watch
list). Text copied from the job description (verify_separately, linked_to),
interview items and reliability notes are not scanned for wording.

The synthesis retries once on a hit (``jd_scoring``). If the hit is still
there, ``apply_rule_fallbacks`` fixes what code can fix safely and the rest
is accepted and logged, so these checks never block a report.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from app.schemas.jd_evaluation import ReportNarrative
from app.services.report_tier import ReportTier

logger = logging.getLogger(__name__)

Rule = Literal["raw_score", "certainty", "fit_wording", "data_quality_area"]

_SNIPPET_RADIUS = 60

_RAW_SCORE = re.compile(
    r"\(\s*\d+(?:\.\d+)?\s*(?:%|/\s*\d+)?\s*\)"  # "(50)", "(50%)", "(23/24)"
    r"|\b\d+(?:\.\d+)?\s*(?:/|out\s+of|of)\s*\d+\b"  # "23/24", "23 out of 24", "2 of 3"
    r"|\b\d+(?:\.\d+)?\s*(?:%|percent\b)"  # "50%", "50 percent"
    r"|\bscored?\s+(?:of\s+)?\d+",  # "score of 50", "scored 50"
    re.IGNORECASE,
)
_PARENTHESISED_NUMBER = re.compile(r"\s*\(\s*\d+(?:\.\d+)?\s*(?:%|/\s*\d+)?\s*\)")

_CERTAINTY = re.compile(
    r"\bdemonstrat(?:es|ed)\b"
    r"|\b(?:the\s+candidate|they)\s+(?:will|maintains?)\b",
    re.IGNORECASE,
)
_FIT = re.compile(
    r"\bwell[\s-]+suited\b"
    r"|\b(?:good|strong|great|ideal|natural|excellent)\s+fit\b"
    r"|\bfits?\s+(?:well|the\s+role|this\s+role|the\s+job|this\s+job)\b"
    r"|\b(?:the\s+candidate|they)\s+(?:fits?|suits?)\b",
    re.IGNORECASE,
)
_DATA_QUALITY = re.compile(
    r"\buniform(?:ly)?\s+(?:respon\w*|agree\w*)"
    r"|\binsufficient[\s_]+data\b"
    r"|\bdata[\s-]+quality\b"
    r"|\bresponse\s+(?:pattern|style)s?\b"
    r"|\b(?:incomplete|unfinished|partial)\s+(?:assessments?|responses?|data)\b"
    r"|\bnot\s+(?:fully\s+)?completed\b"
    r"|\bunanswered\b",
    re.IGNORECASE,
)

_RETRY_HINTS: dict[Rule, str] = {
    "raw_score": "role_alignment evidence must use band wording only, with no numbers or scores",
    "certainty": 'use tendency wording such as "tends to", "suggests" or "may", never certainties',
    "fit_wording": "never say the candidate fits or suits the role",
    "data_quality_area": "put data-quality points in reliability_notes, not areas_to_explore",
}

# Smallest areas_to_explore list per tier (v6 section 5 counts).
_MIN_AREAS: dict[str, int] = {"essentials": 2, "full": 3}


@dataclass(frozen=True)
class RuleHit:
    """One clear v6 rule break.

    Attributes:
        field: JSON path of the string (e.g. ``role_alignment[0].evidence``).
        rule: Which rule it breaks.
        match: The matched text.
        context: Surrounding text, newlines collapsed.
    """

    field: str
    rule: Rule
    match: str
    context: str


def _snippet(text: str, start: int, end: int) -> str:
    left = max(0, start - _SNIPPET_RADIUS)
    right = min(len(text), end + _SNIPPET_RADIUS)
    return " ".join(text[left:right].split())


def _wording_fields(narrative: ReportNarrative) -> Iterator[tuple[str, str]]:
    """Free-text fields that describe the candidate's results."""
    yield "headline", narrative.headline
    for i, text in enumerate(narrative.key_takeaways):
        yield f"key_takeaways[{i}]", text
    yield "executive_summary", narrative.executive_summary
    for i, row in enumerate(narrative.role_alignment):
        yield f"role_alignment[{i}].evidence", row.evidence
    for i, item in enumerate(narrative.competency_breakdown):
        yield f"competency_breakdown[{i}].performance_summary", item.performance_summary
        yield f"competency_breakdown[{i}].role_relevance", item.role_relevance
        for j, note in enumerate(item.subscale_notes):
            yield f"competency_breakdown[{i}].subscale_notes[{j}].note", note.note
    for i, summary in enumerate(narrative.category_summaries):
        yield f"category_summaries[{i}].summary", summary.summary
    for name in ("strengths", "areas_to_explore", "work_environment_notes", "support_suggestions"):
        for i, text in enumerate(getattr(narrative, name)):
            yield f"{name}[{i}]", text


def _in_job_description(job_description: str, word: str) -> bool:
    pattern = re.compile(
        r"(?<!\w)" + re.escape(word).replace(r"\ ", r"[\s\-]+") + r"(?!\w)", re.IGNORECASE
    )
    return bool(pattern.search(job_description or ""))


def find_rule_hits(narrative: ReportNarrative, *, job_description: str = "") -> list[RuleHit]:
    """Find clear v6 rule breaks in the narrative.

    Args:
        narrative: Validated synthesis.
        job_description: HR text; a wording match the JD itself uses is skipped.

    Returns:
        Every hit, in field order.
    """
    hits: list[RuleHit] = []

    def _scan(field: str, text: str, pattern: re.Pattern[str], rule: Rule) -> None:
        for found in pattern.finditer(text or ""):
            word = found.group(0)
            if rule in ("certainty", "fit_wording") and _in_job_description(job_description, word):
                continue
            hits.append(RuleHit(field, rule, word, _snippet(text, found.start(), found.end())))

    for field, text in _wording_fields(narrative):
        if field.startswith("role_alignment["):
            _scan(field, text, _RAW_SCORE, "raw_score")
        if field.startswith("areas_to_explore["):
            _scan(field, text, _DATA_QUALITY, "data_quality_area")
        _scan(field, text, _CERTAINTY, "certainty")
        _scan(field, text, _FIT, "fit_wording")
    return hits


def rule_retry_lines(hits: list[RuleHit]) -> list[str]:
    """One rewrite instruction line per rule hit.

    Args:
        hits: Rule hits from ``find_rule_hits``.

    Returns:
        Bullet lines naming the text, its field and the rule to follow.
    """
    return [f'- "{hit.match}" in {hit.field}: {_RETRY_HINTS[hit.rule]}.' for hit in hits]


def rule_retry_suffix(hits: list[RuleHit]) -> str:
    """Prompt suffix asking for one rewrite that fixes every hit.

    Args:
        hits: Rule hits from ``find_rule_hits``.

    Returns:
        Text appended to the base prompt for the single retry.
    """
    lines = rule_retry_lines(hits)
    return (
        "\n\nYour previous output broke these rules:\n"
        + "\n".join(lines)
        + "\nRewrite the report to fix them and keep everything else the same."
    )


def apply_rule_fallbacks(
    narrative: ReportNarrative,
    report_tier: ReportTier,
    *,
    job_description: str = "",
    log_level: int = logging.WARNING,
) -> list[RuleHit]:
    """Fix in code what can be fixed safely, in place, and log the rest.

    - A bracketed number in role_alignment evidence is removed.
    - A data-quality point in areas_to_explore moves to reliability_notes,
      while the list keeps the tier's minimum count.
    - Certainty and fit wording cannot be rewritten in code; it is logged.

    Args:
        narrative: Synthesis to fix.
        report_tier: ``essentials`` or ``full`` (sets the areas minimum).
        job_description: HR text, for the same skips as ``find_rule_hits``.
        log_level: Level for the log lines (``INFO`` on report reads).

    Returns:
        The hits still present afterwards.
    """
    for row in narrative.role_alignment:
        cleaned = _PARENTHESISED_NUMBER.sub("", row.evidence)
        if cleaned != row.evidence:
            logger.log(
                log_level,
                "report_synthesis_raw_score_removed capability=%s",
                row.capability_key,
            )
            row.evidence = cleaned

    minimum = _MIN_AREAS.get(report_tier, 3)
    kept: list[str] = []
    moved: list[str] = []
    for text in narrative.areas_to_explore:
        if _DATA_QUALITY.search(text):
            moved.append(text)
        else:
            kept.append(text)
    while moved and len(kept) < minimum:
        # Not enough other areas: keep the earliest point rather than leave too few.
        kept.append(moved.pop(0))
    if moved:
        order = {text: i for i, text in enumerate(narrative.areas_to_explore)}
        narrative.areas_to_explore = sorted(kept, key=order.__getitem__)
        known = {" ".join(n.casefold().split()) for n in narrative.reliability_notes}
        for text in moved:
            if " ".join(text.casefold().split()) not in known:
                narrative.reliability_notes.append(text)
        logger.log(
            log_level, "report_synthesis_data_quality_area_moved count=%s", len(moved)
        )

    remaining = find_rule_hits(narrative, job_description=job_description)
    for hit in remaining:
        logger.log(
            log_level,
            "report_synthesis_rule_accepted rule=%s field=%s match=%s context=%s",
            hit.rule,
            hit.field,
            hit.match,
            hit.context,
        )
    return remaining
