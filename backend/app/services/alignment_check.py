"""Code check of role-alignment labels against the v6 rules (prompt v6, OUTPUT RULES).

Gemini picks each ``role_alignment`` label. v6 defines them by what the
results show:

- ``results_strongly_align``: the primary results clearly support what the job
  asks and nothing points the other way.
- ``results_partly_align``: results are mixed or mid-scale, or only supporting
  results exist.
- ``results_show_less_alignment``: primary results sit lower than the job asks,
  or supporting results point the other way.

This module reads the same score table Gemini receives and flags only labels
that are clearly too generous. Anything code cannot read (missing rows,
insufficient data, SJT themes that live in item evidence) counts as
``unknown`` and never causes a rejection, so valid labels are not
over-corrected.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from app.schemas.jd_evaluation import Alignment, ReportNarrative
from app.services.instrument_results import _BIG_FIVE_KEYS, _norm_key

logger = logging.getLogger(__name__)

Signal = Literal["high", "mid", "low", "unknown"]


@dataclass(frozen=True)
class Source:
    """One result that informs a capability.

    Attributes:
        instrument: Prompt instrument key (``cognicheck``, ``mini_ipip`` …).
        measure: ``overall`` (the row band), a Big Five trait, ``ipc`` (the
            interpersonal style) or ``sjt_theme`` (item-level, unreadable here).
        direction: For ``ipc``, which capability defines the supportive end.
    """

    instrument: str
    measure: str = "overall"
    direction: str = ""


# v6 CAPABILITIES table (key | primary results | supporting results).
PRIMARY_SOURCES: dict[str, tuple[Source, ...]] = {
    "cap_analytical": (Source("cognicheck"),),
    "cap_judgment": (Source("sjt"),),
    "cap_initiative": (Source("personal_initiative"),),
    "cap_collaboration": (
        Source("ipip_ipc", "ipc", "collaboration"),
        Source("mini_ipip", "agreeableness"),
    ),
    "cap_influence": (
        Source("ipip_ipc", "ipc", "influence"),
        Source("mini_ipip", "extraversion"),
    ),
    "cap_relationships": (
        Source("ipip_ipc", "ipc", "relationships"),
        Source("mini_ipip", "extraversion"),
    ),
    "cap_organisation": (Source("mini_ipip", "conscientiousness"),),
    "cap_composure": (Source("mini_ipip", "neuroticism"),),
    "cap_curiosity": (Source("mini_ipip", "intellect"),),
    "cap_integrity": (Source("hexaco_hh"),),
}
SUPPORTING_SOURCES: dict[str, tuple[Source, ...]] = {
    "cap_analytical": (Source("crt"),),
    "cap_judgment": (Source("crt"), Source("mini_ipip", "conscientiousness")),
    "cap_initiative": (Source("mini_ipip", "conscientiousness"),),
    "cap_collaboration": (Source("sjt", "sjt_theme"),),
    "cap_influence": (Source("sjt", "sjt_theme"),),
    "cap_relationships": (Source("mini_ipip", "agreeableness"),),
    "cap_organisation": (Source("sjt", "sjt_theme"),),
    "cap_composure": (Source("sjt", "sjt_theme"),),
    "cap_curiosity": (Source("personal_initiative"),),
    "cap_integrity": (Source("sjt", "sjt_theme"),),
}

# Interpersonal octants (style_code) at the supportive and the opposite end of
# each interpersonal capability. Every other octant, and an undifferentiated
# profile, is mid-scale.
_IPC_ENDS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    # "warm and cooperative end"
    "collaboration": (frozenset({"LM", "JK", "NO"}), frozenset({"DE", "BC", "FG"})),
    # "assured, takes charge"
    "influence": (frozenset({"PA", "BC", "NO"}), frozenset({"HI", "FG", "JK"})),
    # "outgoing and sociable"
    "relationships": (frozenset({"NO", "PA", "LM"}), frozenset({"FG", "HI", "DE"})),
}

_BAND_SIGNALS: dict[str, Signal] = {
    # Position bands (CogniCheck, Honesty-Humility, Personal Initiative, Big Five).
    "very_high": "high",
    "high": "high",
    "moderate": "mid",
    "low": "low",
    "very_low": "low",
    # SJT.
    "consistently_strong": "high",
    "generally_sound": "high",
    "mixed": "mid",
    "frequently_weaker": "low",
    # CRT.
    "consistently_reflective": "high",
    "mostly_reflective": "high",
    "mostly_intuitive": "mid",
    "intuitive": "low",
}

_LOWER_LABEL: dict[Alignment, Alignment] = {
    "results_strongly_align": "results_partly_align",
    "results_partly_align": "results_show_less_alignment",
}


def _band_signal(value: Any) -> Signal:
    key = "_".join(str(value or "").strip().lower().replace("-", " ").split())
    return _BAND_SIGNALS.get(key, "unknown")


def _flip(signal: Signal) -> Signal:
    return {"high": "low", "low": "high"}.get(signal, signal)  # type: ignore[return-value]


def _usable(row: Mapping[str, Any]) -> bool:
    completeness = row.get("completeness")
    if isinstance(completeness, Mapping) and (
        completeness.get("insufficient_data") or completeness.get("uniform_responding")
    ):
        return False
    return True


def _trait_signal(row: Mapping[str, Any], trait: str) -> Signal:
    for sub in row.get("subscales") or []:
        if not isinstance(sub, Mapping):
            continue
        if _BIG_FIVE_KEYS.get(_norm_key(str(sub.get("name") or ""))) != trait:
            continue
        signal = _band_signal(sub.get("band") or sub.get("band_label"))
        # Lower reactivity to pressure supports composure.
        return _flip(signal) if trait == "neuroticism" else signal
    return "unknown"


def _ipc_signal(row: Mapping[str, Any], direction: str) -> Signal:
    profile = row.get("interpersonal_profile")
    if not isinstance(profile, Mapping) or direction not in _IPC_ENDS:
        return "unknown"
    code = profile.get("style_code")
    supportive, opposite = _IPC_ENDS[direction]
    if code in supportive:
        return "high"
    if code in opposite:
        return "low"
    return "mid"


def _signals(sources: Iterable[Source], rows: list[Mapping[str, Any]]) -> list[Signal]:
    """One signal per source whose instrument is present in the score table."""
    by_instrument: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        instrument = str(row.get("instrument") or "")
        by_instrument.setdefault(instrument, row)
    signals: list[Signal] = []
    for source in sources:
        row = by_instrument.get(source.instrument)
        if row is None:
            continue
        if not _usable(row) or source.measure == "sjt_theme":
            signals.append("unknown")
        elif source.measure == "overall":
            signals.append(_band_signal(row.get("band")))
        elif source.measure == "ipc":
            signals.append(_ipc_signal(row, source.direction))
        else:
            signals.append(_trait_signal(row, source.measure))
    return signals


def primary_signals(cap_key: str, assessment_scores: list[dict[str, Any]] | None) -> list[Signal]:
    """Signals from the capability's primary results that were completed."""
    return _signals(PRIMARY_SOURCES.get(cap_key, ()), list(assessment_scores or []))


def supporting_signals(
    cap_key: str, assessment_scores: list[dict[str, Any]] | None
) -> list[Signal]:
    """Signals from the capability's supporting results that were completed."""
    return _signals(SUPPORTING_SOURCES.get(cap_key, ()), list(assessment_scores or []))


def allowed_label(
    alignment: Alignment, primary: list[Signal], supporting: list[Signal]
) -> Alignment | None:
    """The most generous label v6 allows, or None when ``alignment`` is fine.

    Args:
        alignment: Label Gemini chose.
        primary: Signals from completed primary results.
        supporting: Signals from completed supporting results.

    Returns:
        A lower label when ``alignment`` is clearly too generous, else None.
    """
    if alignment == "results_strongly_align":
        too_generous = (
            # Only supporting results exist (v6: partly). With no result code
            # can read at all, the label is left to the other checks.
            (not primary and bool(supporting))
            or any(signal in ("mid", "low") for signal in primary)
            or "low" in supporting
        )
    elif alignment == "results_partly_align":
        # Only when every primary result sits low and nothing could make it mixed.
        too_generous = (
            bool(primary)
            and all(signal == "low" for signal in primary)
            and not any(signal in ("high", "unknown") for signal in supporting)
        )
    else:
        return None
    return _LOWER_LABEL[alignment] if too_generous else None


def alignment_problems(
    narrative: ReportNarrative, assessment_scores: list[dict[str, Any]] | None
) -> dict[str, tuple[Alignment, Alignment]]:
    """Role-alignment rows whose label is more generous than v6 allows.

    Args:
        narrative: Parsed synthesis.
        assessment_scores: Server-computed score table sent to Gemini.

    Returns:
        ``{capability_key: (label, allowed_label)}`` for each flagged row.
    """
    problems: dict[str, tuple[Alignment, Alignment]] = {}
    for item in narrative.role_alignment:
        primary = primary_signals(item.capability_key, assessment_scores)
        supporting = supporting_signals(item.capability_key, assessment_scores)
        label = item.alignment
        # Step down until v6 allows the label (strongly can fall two steps).
        while (lower := allowed_label(label, primary, supporting)) is not None:
            label = lower
        if label != item.alignment:
            problems[item.capability_key] = (item.alignment, label)
    return problems


def correct_alignment_labels(
    narrative: ReportNarrative,
    assessment_scores: list[dict[str, Any]] | None,
    *,
    log_level: int = logging.WARNING,
) -> None:
    """Lower each too-generous label to the one v6 allows (in place) and log it.

    Args:
        narrative: Synthesis to correct.
        assessment_scores: Server-computed score table sent to Gemini.
        log_level: Level for the log line (``INFO`` on report reads).
    """
    problems = alignment_problems(narrative, assessment_scores)
    for item in narrative.role_alignment:
        if item.capability_key not in problems:
            continue
        before, after = problems[item.capability_key]
        item.alignment = after
        logger.log(
            log_level,
            "report_synthesis_alignment_corrected capability=%s from=%s to=%s",
            item.capability_key,
            before,
            after,
        )
