"""Clear v6 rule-break checks and corrections applied to stored reports.

Covers ``app.services.v6_rule_check`` (raw scores in role alignment evidence,
certainty wording, fit wording, data-quality points in areas to explore), the
single retry and code fallbacks in the synthesis, and the read-time
corrections that bring reports saved before the v6 follow-ups up to date.

The rule checks are deliberately narrow: the valid-text cases below, taken
from the v6 layout PDFs and the passing fixtures, must never trigger a retry.
"""
from __future__ import annotations

import logging
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.schemas.jd_evaluation import ReportNarrative
from app.schemas.mindq_report import REPORT_SNAPSHOT_SCHEMA
from app.services import jd_scoring
from app.services.jd_scoring import (
    EVAL_STATUS_OK,
    JdScoringService,
    apply_stored_corrections,
    synthesis_cache_key,
)
from app.services.report_service import ReportService
from app.services.report_synthesis import ModuleOutcome
from app.services.v6_rule_check import apply_rule_fallbacks, find_rule_hits, rule_retry_suffix
from tests.test_report_v6 import _payload, _run, essentials_narrative, full_narrative
from tests.test_report_v6_followups import (
    FAIR,
    GENEROUS,
    REAL_SCORES,
    _css,
    _real_full_narrative,
    _selectors,
)

# Wording from the two real Full reports (QA, December 2026).
RAW_SCORE_EVIDENCE = (
    "CogniCheck resulted in a moderate score (50), while the Cognitive Reflection "
    "Test showed 2 of 3 correct."
)
DATA_QUALITY_AREA = (
    "May show uniform agreement on self-report initiative scales, so exploring "
    "real-world examples will provide helpful depth."
)


def _narrative(data: dict) -> ReportNarrative:
    return ReportNarrative.model_validate(data)


def _rules(data: dict, jd: str = "") -> list[tuple[str, str]]:
    return [(hit.rule, hit.field) for hit in find_rule_hits(_narrative(data), job_description=jd)]


# ── What counts as a clear break ─────────────────────────────────────────────


@pytest.mark.parametrize(
    "evidence",
    [
        RAW_SCORE_EVIDENCE,
        "The Situational Judgment Test resulted in a consistently strong score of 23 out of 24.",
        "CogniCheck sat at 50% on the reasoning questions.",
        "The SJT result was 20/24.",
        "The candidate scored 50 percent on reasoning.",
    ],
)
def test_numbers_in_role_alignment_evidence_are_flagged(evidence):
    data = full_narrative()
    data["role_alignment"][0]["evidence"] = evidence
    assert ("raw_score", "role_alignment[0].evidence") in _rules(data)


@pytest.mark.parametrize(
    ("field", "text"),
    [
        ("executive_summary", "The candidate demonstrates strong workplace judgement."),
        ("strengths", "Demonstrates strong situational judgment regarding team collaboration."),
        ("work_environment_notes", "Low neuroticism responses suggest the candidate will adapt smoothly."),
        ("strengths", "They maintain steady output under busy periods."),
        ("strengths", "Shows an outgoing interpersonal style well-suited for proactive prospecting."),
        ("work_environment_notes", "The outgoing style and high extraversion fit well with client work."),
        ("executive_summary", "Results suggest the candidate is a good fit for this role."),
    ],
)
def test_certainty_and_fit_wording_is_flagged(field, text):
    data = full_narrative()
    if isinstance(data[field], list):
        data[field][0] = text
    else:
        data[field] = text
    assert {rule for rule, _ in _rules(data)} & {"certainty", "fit_wording"}


def test_data_quality_point_in_areas_to_explore_is_flagged():
    data = full_narrative()
    data["areas_to_explore"][2] = DATA_QUALITY_AREA
    assert ("data_quality_area", "areas_to_explore[2]") in _rules(data)


# ── What must not count (no unnecessary retries) ─────────────────────────────


def test_passing_fixtures_have_no_rule_hits():
    assert _rules(full_narrative()) == []
    assert _rules(essentials_narrative()) == []


@pytest.mark.parametrize(
    "text",
    [
        # Layout PDF sample wording (Essentials and Full).
        "A largely independent role may suit the candidate's high initiative and organisation.",
        "Busy periods with occasional peaks may suit their low reactivity to pressure.",
        "Very high initiative suggests readiness to pursue leads without close direction.",
        "Tends to follow through reliably, supporting ownership of a client pipeline (Critical).",
        # Tendency wording that only resembles a certainty.
        "A moderate result suggests a balance between maintaining team harmony and outcomes.",
        "The role will need steady follow-up with clients.",
        "May need time to fit in with a new team's routines.",
    ],
)
def test_valid_v6_wording_is_not_flagged(text):
    data = full_narrative()
    data["strengths"][0] = text
    assert _rules(data) == []


def test_numbers_are_allowed_outside_role_alignment_evidence():
    data = full_narrative()
    data["competency_breakdown"][0]["performance_summary"] = (
        "Performance is consistently strong at 23 / 24 across workplace scenarios."
    )
    assert _rules(data) == []


def test_data_quality_wording_is_allowed_in_reliability_notes():
    data = full_narrative()
    data["reliability_notes"] = ["The Personal Initiative scale showed uniform responding."]
    assert _rules(data) == []


def test_job_description_wording_and_copied_requirements_are_skipped():
    data = full_narrative()
    data["verify_separately"] = ["Demonstrated negotiation and client relationship skills."]
    assert _rules(data) == []
    data["strengths"][0] = "Demonstrated organisation across busy periods."
    assert _rules(data, jd="Demonstrated negotiation skills are required.") == []
    assert _rules(data) == [("certainty", "strengths[0]")]


def test_interview_items_are_not_scanned_for_wording():
    data = full_narrative()
    data["interview_focus_areas"][0]["why"] = "The candidate will run demos for new clients."
    assert _rules(data) == []


# ── Retry, then fallback ─────────────────────────────────────────────────────


def _dirty_full() -> dict:
    data = full_narrative()
    data["role_alignment"][0]["evidence"] = RAW_SCORE_EVIDENCE
    data["strengths"][0] = "Demonstrates strong situational judgment."
    data["areas_to_explore"].append(DATA_QUALITY_AREA)
    return data


def test_clean_report_makes_one_call_only():
    _narrative_, calls = _run([full_narrative()], tier="full")
    assert calls["n"] == 1


def test_rule_break_retries_once_and_uses_the_clean_rewrite(caplog):
    with caplog.at_level(logging.WARNING):
        narrative, calls = _run([_dirty_full(), full_narrative()], tier="full")
    assert calls["n"] == 2
    assert narrative.strengths == full_narrative()["strengths"]
    retry_prompt = calls["prompts"][1]
    assert "role_alignment evidence must use band wording only" in retry_prompt
    assert "tendency wording" in retry_prompt
    assert "put data-quality points in reliability_notes" in retry_prompt
    assert "report_synthesis_rule_match rule=raw_score" in caplog.text
    assert "report_synthesis_rule_accepted" not in caplog.text


def test_rule_break_left_after_the_retry_is_fixed_or_accepted(caplog):
    with caplog.at_level(logging.WARNING):
        narrative, calls = _run([_dirty_full()], tier="full")
    assert calls["n"] == 2  # one retry, never more
    assert narrative.role_alignment[0].evidence == (
        "CogniCheck resulted in a moderate score, while the Cognitive Reflection "
        "Test showed 2 of 3 correct."
    )
    assert DATA_QUALITY_AREA not in narrative.areas_to_explore
    assert DATA_QUALITY_AREA in narrative.reliability_notes
    assert narrative.strengths[0] == "Demonstrates strong situational judgment."
    assert "report_synthesis_raw_score_removed capability=cap_relationships" in caplog.text
    assert "report_synthesis_data_quality_area_moved count=1" in caplog.text
    assert "report_synthesis_rule_accepted rule=certainty field=strengths[0]" in caplog.text


def test_rule_retry_suffix_lists_every_hit():
    hits = find_rule_hits(_narrative(_dirty_full()))
    suffix = rule_retry_suffix(hits)
    assert suffix.count("\n- ") == len(hits)
    assert '"(50)" in role_alignment[0].evidence' in suffix


@pytest.mark.parametrize(("tier", "builder"), [("full", full_narrative), ("essentials", essentials_narrative)])
def test_data_quality_point_stays_when_moving_it_leaves_too_few_areas(tier, builder):
    data = builder()
    data["areas_to_explore"][-1] = DATA_QUALITY_AREA
    narrative = _narrative(data)
    apply_rule_fallbacks(narrative, tier)
    assert narrative.areas_to_explore == data["areas_to_explore"]
    assert DATA_QUALITY_AREA not in narrative.reliability_notes


def test_moved_point_keeps_the_order_of_the_other_areas():
    data = full_narrative()
    data["areas_to_explore"] = ["May prefer one.", DATA_QUALITY_AREA, "May prefer two.", "May prefer three."]
    narrative = _narrative(data)
    apply_rule_fallbacks(narrative, "full")
    assert narrative.areas_to_explore == ["May prefer one.", "May prefer two.", "May prefer three."]


# ── Stored reports pick up the follow-ups ────────────────────────────────────


def test_snapshot_schema_is_bumped_so_saved_reports_rebuild():
    assert REPORT_SNAPSHOT_SCHEMA == 4


def _stored_real_report() -> dict:
    data = _real_full_narrative(GENEROUS)
    data["role_alignment"][0]["evidence"] = RAW_SCORE_EVIDENCE
    data["interview_focus_areas"][0]["listen_for"] = "Look for specific steps and the outcome."
    return data


def test_stored_corrections_lower_labels_and_clean_evidence(caplog):
    narrative = _narrative(_stored_real_report())
    with caplog.at_level(logging.INFO):
        apply_stored_corrections(narrative, assessment_scores=REAL_SCORES, report_tier="full")
    assert {row.capability_key: row.alignment for row in narrative.role_alignment} == FAIR
    assert "(50)" not in narrative.role_alignment[0].evidence
    corrected = [r for r in caplog.records if "alignment_corrected" in r.getMessage()]
    assert corrected and all(r.levelno == logging.INFO for r in corrected)


def _session_returning(row) -> MagicMock:
    result = MagicMock()
    result.scalars.return_value.first.return_value = row
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    return session


@pytest.mark.asyncio
async def test_read_cached_applies_the_corrections_to_a_saved_narrative(monkeypatch):
    monkeypatch.setattr(jd_scoring, "prompt_assessments", lambda _outcomes: REAL_SCORES)
    package = SimpleNamespace(
        description="Build backend services.", target_role="Engineer", title="Pack", report_plan="B"
    )
    outcomes = [
        ModuleOutcome(
            key="A1", id=uuid4(), title="CogniCheck", category="cognitive", score=50.0, completed_at=None
        )
    ]
    row = SimpleNamespace(
        jd_hash=synthesis_cache_key(package.description, outcomes, "full"),
        status=EVAL_STATUS_OK,
        payload=_stored_real_report(),
        generated_at=None,
    )
    cached = await JdScoringService.read_cached(
        _session_returning(row),
        candidate=SimpleNamespace(id=uuid4()),
        package=package,
        outcomes=outcomes,
    )
    assert cached.state == "ok"
    narrative = cached.narrative
    assert {r.capability_key: r.alignment for r in narrative.role_alignment} == FAIR
    assert "(50)" not in narrative.role_alignment[0].evidence
    assert all(not item.listen_for.lower().startswith("look for") for item in narrative.interview_focus_areas)


# ── Layout match with the v6 layout PDFs ─────────────────────────────────────


LAYOUT_COLUMNS = {"capability": 30, "importance": 11, "result": 24, "evidence": 35}


def _rule_body(css: str, selector: str) -> str:
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        if selector in [part.strip() for part in selectors.split(",")]:
            return body
    raise AssertionError(f"no rule for {selector}")


def test_role_alignment_columns_use_the_layout_widths():
    css = _css()
    html = ReportService.render_report_html(_payload(full_narrative(), "full"))
    # Fixed layout reads widths from <col>, so the widths must be set there.
    assert ".mq-align-table" in _selectors(css, "table-layout: fixed")
    cols = re.search(r'<table class="mq-align-table">\s*<colgroup>(.*?)</colgroup>', html, re.S)
    assert cols, "role alignment table needs a <colgroup>"
    names = re.findall(r'<col class="mq-align-col-(\w+)"', cols.group(1))
    assert names == list(LAYOUT_COLUMNS)
    for name, percent in LAYOUT_COLUMNS.items():
        assert f"width: {percent}%" in _rule_body(css, f".mq-align-col-{name}")
    assert sum(LAYOUT_COLUMNS.values()) == 100
    # Body cells no longer carry widths that fixed layout would ignore.
    assert "width" not in _rule_body(css, ".mq-align-capability")
    assert "width" not in _rule_body(css, ".mq-align-importance")


@pytest.mark.parametrize(("tier", "builder"), [("essentials", essentials_narrative), ("full", full_narrative)])
def test_notes_are_italic_like_the_layout(tier, builder):
    css = _css()
    html = ReportService.render_report_html(_payload(builder(), tier))
    assert "font-style: italic" in _rule_body(css, ".mq-note")
    note = "mq-label-note" if tier == "full" else "mq-note"
    assert 'class="mq-note' in html and note in html
    if tier == "full":
        assert "mq-interview-note" in html


def test_footer_is_small_and_spans_the_content_width():
    css = _css()
    assert "font-size: 6.2pt" in _rule_body(css, ".mq-footer-text")
    left = re.search(r"@bottom-left \{[^}]*width: (\d+)mm", css).group(1)
    right = re.search(r"@bottom-right \{[^}]*width: (\d+)mm", css).group(1)
    assert int(left) + int(right) == 178  # 210 mm paper less two 16 mm margins
    assert "font-size: 6.2pt" in re.search(r"@bottom-right \{([^}]*)\}", css).group(1)


def test_strengths_and_areas_use_dark_disc_bullets():
    css = _css()
    assert "list-style-type: disc" in _rule_body(css, ".mq-list")
    for selector in (".mq-sr-strengths .mq-list li::marker", ".mq-sr-risks .mq-list li::marker"):
        assert "color: #1F1B3A" in _rule_body(css, selector)


def test_alignment_label_wraps_inside_its_column():
    body = _rule_body(_css(), ".mq-align-label")
    assert "white-space: normal" in body and "max-width: 100%" in body
    assert "nowrap" not in body
