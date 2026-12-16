"""MindQ report v6 follow-ups (docs/MindQ_Report_Prompt_v6.md).

Covers the alignment-label check against the v6 CAPABILITIES table and
alignment rules, interview ordering and "Listen for" cleanup, tier separation
(including stored snapshots), no NEW/UPDATED badges, and A4 breaks that let
bullet sections continue across pages.
"""
from __future__ import annotations

import copy
import logging
import re
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.api.v1 import candidate_reports
from app.schemas.jd_evaluation import CAPABILITY_LABELS, CAPABILITY_SOURCES, ReportNarrative
from app.schemas.mindq_report import REPORT_SNAPSHOT_SCHEMA, MindQReportResponse
from app.services.alignment_check import (
    _IPC_ENDS,
    PRIMARY_SOURCES,
    SUPPORTING_SOURCES,
    Source,
    alignment_problems,
    allowed_label,
    primary_signals,
    supporting_signals,
)
from app.services.instrument_results import IPC_DISPLAY_NAMES
from app.services.jd_scoring import JdScoringUnavailable
from app.services.report_service import ReportService
from tests.test_report_v6 import (
    LABEL,
    _alignment,
    _coverage,
    _payload,
    _run,
    _text,
    essentials_narrative,
    full_narrative,
)
from tests.v6_fixtures import interview_items

_DOC = Path(__file__).resolve().parents[2] / "docs" / "MindQ_Report_Prompt_v6.md"


# ── Score rows ────────────────────────────────────────────────────────────────


def _row(instrument: str, band: str | None = None, **extra) -> dict:
    row = {
        "assessment_key": instrument,
        "assessment_name": instrument,
        "category": "Cognitive",
        "instrument": instrument,
        "completeness": {"insufficient_data": False, "uniform_responding": False},
    }
    if band is not None:
        row["band"] = band
    row.update(extra)
    return row


def _big_five(**bands: str) -> dict:
    names = {
        "extraversion": "Surgency or Extraversion",
        "agreeableness": "Agreeableness",
        "conscientiousness": "Conscientiousness",
        "neuroticism": "Neuroticism",
        "intellect": "Intellect or Imagination",
    }
    return _row(
        "mini_ipip",
        subscales=[{"name": names[trait], "band_label": band} for trait, band in bands.items()],
    )


def _ipc(style_code: str | None) -> dict:
    return _row("ipip_ipc", interpersonal_profile={"style_code": style_code})


# The real QA report (Associate Software Engineer, Full tier).
REAL_SCORES = [
    _row("cognicheck", "Moderate"),
    _row(
        "hexaco_hh",
        "Low",
        subscales=[{"name": "Fairness", "band": "high"}, {"name": "Modesty", "band": "very_low"}],
    ),
    _ipc("BC"),  # Competitive and calculating
]


# ── 3. Sources match the v6 CAPABILITIES table ───────────────────────────────

_TRAITS = ("conscientiousness", "agreeableness", "extraversion", "neuroticism", "intellect")
_IPC_DIRECTION = {
    "cap_collaboration": "collaboration",
    "cap_influence": "influence",
    "cap_relationships": "relationships",
}


def _doc_sources(cap: str, text: str) -> tuple[Source, ...]:
    """Translate one cell of the v6 CAPABILITIES table into sources."""
    out = []
    for part in (piece.strip() for piece in text.split(";")):
        if part.startswith("Big Five "):
            trait = next(t for t in _TRAITS if part[len("Big Five ") :].startswith(t))
            out.append(Source("mini_ipip", trait))
        elif part.startswith("interpersonal style"):
            out.append(Source("ipip_ipc", "ipc", _IPC_DIRECTION[cap]))
        elif part.startswith("SJT "):
            out.append(Source("sjt", "sjt_theme"))
        else:
            out.append(Source(part))
    return tuple(out)


def _doc_table() -> dict[str, tuple[str, str]]:
    section = _DOC.read_text(encoding="utf-8").split("CAPABILITIES (key | label")[1]
    table = {}
    for line in section.splitlines()[1:]:
        if not line.startswith("- cap_"):
            break
        key, _label, primary, supporting = (cell.strip() for cell in line[2:].split("|"))
        table[key] = (primary, supporting)
    return table


def test_sources_match_the_v6_capabilities_table_for_all_ten_capabilities():
    table = _doc_table()
    assert set(table) == set(CAPABILITY_LABELS) == set(PRIMARY_SOURCES) == set(SUPPORTING_SOURCES)
    for cap, (primary, supporting) in table.items():
        assert PRIMARY_SOURCES[cap] == _doc_sources(cap, primary), cap
        assert SUPPORTING_SOURCES[cap] == _doc_sources(cap, supporting), cap
        # Same instruments as the assessed-flag mapping already in use.
        instruments = {s.instrument for s in (*PRIMARY_SOURCES[cap], *SUPPORTING_SOURCES[cap])}
        assert instruments == CAPABILITY_SOURCES[cap], cap


@pytest.mark.parametrize(
    ("direction", "supportive", "opposite"),
    [
        # The doc names the supportive end; the opposite octant is 180 degrees away.
        ("collaboration", "Warm and cooperative", "Tough-minded and detached"),
        ("influence", "Assured and takes charge", "Quiet and deferential"),
        ("relationships", "Outgoing and sociable", "Reserved and private"),
    ],
)
def test_interpersonal_ends_follow_the_named_style(direction, supportive, opposite):
    code = {name: code for code, name in IPC_DISPLAY_NAMES.items()}
    ends_supportive, ends_opposite = _IPC_ENDS[direction]
    assert code[supportive] in ends_supportive
    assert code[opposite] in ends_opposite
    assert not ends_supportive & ends_opposite


# ── 3. Valid v6 labels are never corrected ───────────────────────────────────


def _narrative_with(rows: list[dict]) -> ReportNarrative:
    data = full_narrative()
    data["role_alignment"] = rows
    data["priority_coverage"] = [_coverage(r["capability_key"], r["importance"], True) for r in rows]
    return ReportNarrative.model_validate(data)


def _label(cap: str, alignment: str) -> dict:
    return {**_alignment(cap, "important"), "alignment": alignment}


VALID = [
    # results_strongly_align: primary results clearly support, nothing points the other way.
    ("cap_analytical", "results_strongly_align", [_row("cognicheck", "High")]),
    ("cap_analytical", "results_strongly_align",
     [_row("cognicheck", "Very high"), _row("crt", "Mostly reflective")]),
    ("cap_judgment", "results_strongly_align", [_row("sjt", "Consistently strong")]),
    ("cap_judgment", "results_strongly_align", [_row("sjt", "Generally sound")]),
    ("cap_composure", "results_strongly_align", [_big_five(neuroticism="Low")]),
    ("cap_collaboration", "results_strongly_align", [_ipc("LM"), _big_five(agreeableness="High")]),
    ("cap_integrity", "results_strongly_align", [_row("hexaco_hh", "High"), _row("sjt", "Mixed")]),
    # results_partly_align: mixed or mid-scale results, or only supporting results.
    ("cap_analytical", "results_partly_align", [_row("cognicheck", "Moderate")]),
    ("cap_analytical", "results_partly_align",
     [_row("cognicheck", "Low"), _row("crt", "Consistently reflective")]),
    ("cap_analytical", "results_partly_align", [_row("crt", "Intuitive")]),
    ("cap_initiative", "results_partly_align", [_big_five(conscientiousness="High")]),
    ("cap_integrity", "results_partly_align", [_row("hexaco_hh", "Low"), _row("sjt", "Mixed")]),
    ("cap_collaboration", "results_partly_align", [_ipc("PA")]),
    ("cap_collaboration", "results_partly_align", [_ipc(None)]),  # undifferentiated
    ("cap_relationships", "results_partly_align",
     [_ipc("FG"), _big_five(extraversion="Low", agreeableness="High")]),
    # Unreadable or flagged data never causes a rejection.
    ("cap_analytical", "results_partly_align",
     [_row("cognicheck", "Low", completeness={"insufficient_data": True})]),
    ("cap_analytical", "results_strongly_align", [_row("cognicheck", "Some new band")]),
    ("cap_analytical", "results_strongly_align", [{"assessment_key": "A1", "band": "Low"}]),
    # The lower labels are never touched.
    ("cap_analytical", "results_show_less_alignment", [_row("cognicheck", "Very high")]),
    ("cap_analytical", "not_assessed", [_row("cognicheck", "Very high")]),
]


@pytest.mark.parametrize(("cap", "alignment", "scores"), VALID)
def test_valid_v6_labels_are_left_alone(cap, alignment, scores):
    assert alignment_problems(_narrative_with([_label(cap, alignment)]), scores) == {}


TOO_GENEROUS = [
    ("cap_analytical", "results_strongly_align", [_row("cognicheck", "Moderate")], "results_partly_align"),
    ("cap_analytical", "results_strongly_align",
     [_row("cognicheck", "High"), _row("crt", "Intuitive")], "results_partly_align"),
    ("cap_analytical", "results_strongly_align", [_row("crt", "Mostly reflective")], "results_partly_align"),
    ("cap_composure", "results_partly_align", [_big_five(neuroticism="High")],
     "results_show_less_alignment"),
    ("cap_collaboration", "results_strongly_align", [_ipc("LM"), _big_five(agreeableness="Moderate")],
     "results_partly_align"),
    # Strongly with every primary result low falls two steps.
    ("cap_integrity", "results_strongly_align", [_row("hexaco_hh", "Very low")],
     "results_show_less_alignment"),
]


@pytest.mark.parametrize(("cap", "alignment", "scores", "expected"), TOO_GENEROUS)
def test_too_generous_labels_are_flagged(cap, alignment, scores, expected):
    problems = alignment_problems(_narrative_with([_label(cap, alignment)]), scores)
    assert problems == {cap: (alignment, expected)}


def test_signals_read_bands_traits_and_interpersonal_style():
    assert primary_signals("cap_analytical", REAL_SCORES) == ["mid"]
    assert primary_signals("cap_integrity", REAL_SCORES) == ["low"]
    assert primary_signals("cap_collaboration", REAL_SCORES) == ["low"]  # no Big Five row
    assert supporting_signals("cap_integrity", [*REAL_SCORES, _row("sjt", "Mixed")]) == ["unknown"]
    assert primary_signals("cap_composure", [_big_five(neuroticism="Very high")]) == ["low"]
    assert allowed_label("results_partly_align", [], ["low"]) is None


def test_real_report_labels_are_lowered_to_what_v6_allows():
    rows = [
        _label("cap_analytical", "results_strongly_align"),
        _label("cap_collaboration", "results_partly_align"),
        _label("cap_integrity", "results_partly_align"),
    ]
    assert alignment_problems(_narrative_with(rows), REAL_SCORES) == {
        "cap_analytical": ("results_strongly_align", "results_partly_align"),
        "cap_collaboration": ("results_partly_align", "results_show_less_alignment"),
        "cap_integrity": ("results_partly_align", "results_show_less_alignment"),
    }


def _real_full_narrative(alignments: dict[str, str]) -> dict:
    data = full_narrative()
    data["role_alignment"] = [_label(cap, label) for cap, label in alignments.items()]
    data["priority_coverage"] = [_coverage(cap, "important", True) for cap in alignments]
    return data


GENEROUS = {
    "cap_analytical": "results_strongly_align",
    "cap_collaboration": "results_partly_align",
    "cap_integrity": "results_partly_align",
}
FAIR = {
    "cap_analytical": "results_partly_align",
    "cap_collaboration": "results_show_less_alignment",
    "cap_integrity": "results_show_less_alignment",
}


def test_generous_labels_retry_once_then_are_corrected_and_logged(caplog):
    with caplog.at_level(logging.WARNING):
        narrative, calls = _run([_real_full_narrative(GENEROUS)], tier="full", scores=REAL_SCORES)
    assert calls["n"] == 2
    assert {row.capability_key: row.alignment for row in narrative.role_alignment} == FAIR
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "alignment_too_generous=" in logged
    assert (
        "report_synthesis_alignment_corrected capability=cap_analytical "
        "from=results_strongly_align to=results_partly_align"
    ) in logged


def test_fair_labels_on_retry_are_used_without_correction(caplog):
    with caplog.at_level(logging.WARNING):
        narrative, calls = _run(
            [_real_full_narrative(GENEROUS), _real_full_narrative(FAIR)],
            tier="full",
            scores=REAL_SCORES,
        )
    assert calls["n"] == 2
    assert {row.capability_key: row.alignment for row in narrative.role_alignment} == FAIR
    assert "report_synthesis_alignment_corrected" not in caplog.text


def test_fair_labels_pass_first_time():
    _narrative, calls = _run([_real_full_narrative(FAIR)], tier="full", scores=REAL_SCORES)
    assert calls["n"] == 1


# ── 4. Interview order and "Listen for" ──────────────────────────────────────


def _item(topic: str, linked_to: str, listen_for: str = "Specific steps and the outcome.") -> dict:
    return {
        "topic": topic,
        "linked_to": linked_to,
        "why": "Worth exploring for this job.",
        "questions": [f"Walk me through a recent example of {topic.lower()}."],
        "listen_for": listen_for,
    }


def _ordered(items: list[dict]) -> list[str]:
    data = essentials_narrative()
    data["priority_coverage"] = [
        _coverage("cap_relationships", "critical", True),
        _coverage("cap_initiative", "critical", False),
        _coverage("cap_organisation", "important", False),
    ]
    data["interview_focus_areas"] = items
    return [item.topic for item in ReportNarrative.model_validate(data).interview_focus_areas]


def test_interview_items_follow_the_v6_order():
    topics = _ordered(
        [
            _item("Organisation", "Priority: Organisation and dependability (Important), not assessed"),
            _item("Feedback", "Main responsibility 2: Write and test clean code"),
            _item("Initiative", "Priority: Initiative and ownership (Critical), not assessed"),
            _item("Teamwork", "Work involves: Work closely with their own team (Often)"),
            # Critical priority named by its label, without the "(Critical)" tag.
            _item("Client rapport", "Priority: Building relationships and communicating"),
        ]
    )
    assert topics == ["Client rapport", "Feedback", "Teamwork", "Initiative", "Organisation"]


def test_interview_order_is_stable_and_idempotent():
    items = interview_items(4)
    data = {**essentials_narrative(), "interview_focus_areas": items}
    once = ReportNarrative.model_validate(data)
    twice = ReportNarrative.model_validate(once.model_dump())
    assert [i.topic for i in once.interview_focus_areas] == [i.topic for i in twice.interview_focus_areas]
    # "Analytical trade-offs" links to a Critical priority, so it moves first;
    # the rest keep Gemini's order.
    assert [i.topic for i in once.interview_focus_areas] == [
        "Analytical trade-offs",
        "Prioritising shifting work",
        "Working with the team",
        "Owning client follow-up",
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Look for specific tracking methods and follow-through.",
         "specific tracking methods and follow-through."),
        ("look for: the steps they took on their own.", "the steps they took on their own."),
        ("Look for   Concrete outcomes.", "Concrete outcomes."),
        ("Specific steps, who they involved, and the outcome.",
         "Specific steps, who they involved, and the outcome."),
        ("Look forward-looking plans are welcome.", "Look forward-looking plans are welcome."),
        ("Look for", "Look for"),
    ],
)
def test_listen_for_drops_a_leading_look_for(raw, expected):
    data = essentials_narrative()
    data["interview_focus_areas"] = copy.deepcopy(data["interview_focus_areas"])
    data["interview_focus_areas"][0]["listen_for"] = raw
    narrative = ReportNarrative.model_validate(data)
    assert {item.listen_for for item in narrative.interview_focus_areas} >= {expected}


def test_duplicate_interview_topic_is_dropped():
    data = full_narrative()
    data["interview_focus_areas"] = [*interview_items(4), {**interview_items(1)[0], "topic": " prioritising  SHIFTING work "}]
    narrative, calls = _run([data], tier="full")
    assert calls["n"] == 1
    assert len(narrative.interview_focus_areas) == 4


def test_duplicate_that_leaves_too_few_items_fails_the_tier_check():
    data = full_narrative()
    data["interview_focus_areas"] = [*interview_items(3), interview_items(1)[0]]
    with pytest.raises(JdScoringUnavailable, match="interview_focus_areas_count=3"):
        _run([data], tier="full")


# ── 1. Tier separation ───────────────────────────────────────────────────────


def test_essentials_never_renders_role_alignment_even_if_the_payload_has_it():
    narrative = {**essentials_narrative(), "role_alignment": [_alignment("cap_relationships", "critical")]}
    html = ReportService.render_report_html(_payload(narrative, "essentials"))
    assert 'aria-label="Role alignment"' not in html
    assert LABEL not in _text(html)
    assert 'aria-label="Priority coverage"' in html


def _stored(tier: str) -> SimpleNamespace:
    report = MindQReportResponse(
        candidate_id=uuid4(),
        company_name="Acme",
        candidate_full_name="Pat Lee",
        candidate_email="pat@ex.com",
        target_role="Analyst",
        total_assessments_completed=3,
        executive_summary="Stored summary.",
        synthesis_status="ok",
        report_tier=tier,
        snapshot_schema=REPORT_SNAPSHOT_SCHEMA,
    )
    return SimpleNamespace(payload=report.model_dump(mode="json"), synthesis_status="ok")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("plan", "snapshot_tier", "served"),
    [("A", "essentials", True), ("B", "full", True), ("A", "full", False), ("C", "essentials", False)],
)
async def test_snapshot_is_served_only_when_its_tier_matches_the_plan(
    monkeypatch, plan, snapshot_tier, served
):
    live = object()

    async def assemble(*_args, **_kwargs):
        return live

    monkeypatch.setattr(candidate_reports, "assemble_technical_report_data", assemble)
    preloaded = candidate_reports.PreloadedReport(
        context=candidate_reports.ReportContext(package=SimpleNamespace(report_plan=plan), corporate=None),
        snapshot_row=_stored(snapshot_tier),
    )
    candidate = SimpleNamespace(id=uuid4())
    result = await candidate_reports.build_technical_report_data(None, candidate, preloaded=preloaded)
    if served:
        assert result is not live and result.report_tier == snapshot_tier
    else:
        assert result is live


# ── 2. No NEW / UPDATED badges ───────────────────────────────────────────────


@pytest.mark.parametrize(("tier", "build"), [("essentials", essentials_narrative), ("full", full_narrative)])
def test_reports_carry_no_section_badges(tier, build):
    html = ReportService.render_report_html(_payload(build(), tier))
    assert "mq-badge" not in html
    body = html[html.index("<body") :]
    assert not re.search(r">\s*(New|Updated)\s*<", body)
    for heading in ("Interview focus areas", "Reliability notes", "Verify separately"):
        assert f'<h2 class="mq-section-title">{heading}</h2>' in html


# ── 5. A4 pagination ─────────────────────────────────────────────────────────


def _css() -> str:
    html = ReportService.render_report_html(_payload(full_narrative(), "full"))
    css = re.search(r"<style>(.*?)</style>", html, re.S).group(1)
    return re.sub(r"\s+", " ", re.sub(r"/\*.*?\*/", " ", css, flags=re.S))


def _selectors(css: str, declaration: str) -> list[str]:
    return [
        selector.strip()
        for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
        if declaration in body
        for selector in selectors.split(",")
    ]


def test_bullet_sections_break_between_bullets_on_a4():
    css = _css()
    html = ReportService.render_report_html(_payload(full_narrative(), "full"))
    for section in ("Work environment notes", "Support suggestions", "Verify separately", "Reliability notes"):
        assert re.search(rf'<section class="[^"]*mq-dot-section[^"]*" aria-label="{section}"', html)
    avoid = _selectors(css, "break-inside: avoid")
    for loose in (".mq-dot-section", ".mq-verify", ".mq-reliability", ".mq-work-environment", ".mq-support"):
        assert loose not in avoid
    assert ".mq-dot-section" in _selectors(css, "break-inside: auto")
    # Each bullet and each card stays whole; a heading stays with its first item.
    for whole in (".mq-dot-list li", ".mq-ifa-card", ".mq-coverage-row", ".mq-responsible-use"):
        assert whole in avoid
    assert ".mq-section-title" in _selectors(css, "break-after: avoid")
    assert "size: A4 portrait;" in css
