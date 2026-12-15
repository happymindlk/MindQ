"""MindQ report prompt v6 (docs/MindQ_Report_Prompt_v6.md).

Covers the report tier set from the package plan, the verbatim prompt, the
tier checks in code, the interview-question check, section-level holds, the
HTTP payload mapping and both rendered layouts (Essentials and Full).
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.prompts import jd_scoring as jd_prompt
from app.prompts.boundaries import UNTRUSTED_DATA_RULES
from app.schemas.jd_evaluation import CAPABILITY_LABELS, ReportNarrative
from app.schemas.mindq_report import interview_focus_for_report, priority_coverage_for_report
from app.services.jd_scoring import (
    HELD_SECTION_TEXT,
    HeldForReviewError,
    JdScoringUnavailable,
    assessed_capabilities,
    find_question_matches,
    find_wording_matches,
    score_against_jd_with_model,
)
from app.services.report_service import ReportService
from app.services.report_tier import (
    normalize_report_plan,
    report_tier_for_package,
    report_tier_for_plan,
)
from tests.v6_fixtures import interview_items

_DOC = Path(__file__).resolve().parents[2] / "docs" / "MindQ_Report_Prompt_v6.md"

# One completed assessment per category (Plan A shape).
ESSENTIALS_SCORES = [
    {"assessment_key": "A1", "assessment_name": "CogniCheck", "category": "Cognitive",
     "instrument": "cognicheck", "band": "Moderate", "completeness": {}},
    {"assessment_key": "A2", "assessment_name": "Honesty-Humility", "category": "Personality",
     "instrument": "hexaco_hh", "band": "Moderate", "completeness": {}},
    {"assessment_key": "A3", "assessment_name": "Interpersonal Circumplex", "category": "Behavioral",
     "instrument": "ipip_ipc", "completeness": {}},
]


def _coverage(key: str, importance: str, assessed: bool) -> dict:
    return {
        "capability_key": key,
        "capability_label": CAPABILITY_LABELS[key],
        "importance": importance,
        "assessed": assessed,
    }


def _alignment(key: str, importance: str) -> dict:
    return {
        "capability_key": key,
        "capability_label": CAPABILITY_LABELS[key],
        "importance": importance,
        "alignment": "results_partly_align",
        "confidence": "moderate",
        "evidence": "The results are mid-scale for this priority.",
    }


def _breakdown() -> list[dict]:
    return [
        {"assessment_key": "A1", "assessment_name": "CogniCheck",
         "performance_summary": "Reasoning results sit in the moderate band.",
         "role_relevance": "This relates to building numbers-based proposals.",
         "subscale_notes": [{"subscale_key": "verbal", "note": "Must be dropped."}]},
        {"assessment_key": "A2", "assessment_name": "Honesty-Humility",
         "performance_summary": "The overall result is moderate.",
         "role_relevance": "This relates to handling confidential pricing.",
         "subscale_notes": [
             {"subscale_key": "fairness", "note": "High fairness relates to pricing."},
             {"subscale_key": "sincerity", "note": "Sincerity is moderate."},
             {"subscale_key": "modesty", "note": "A third note is trimmed on essentials."},
         ]},
        {"assessment_key": "A3", "assessment_name": "Interpersonal Circumplex",
         "performance_summary": "The style is warm and cooperative.",
         "role_relevance": "This relates to long-term client relationships."},
    ]


def essentials_narrative() -> dict:
    """A Plan A narrative that passes every v6 essentials check."""
    return {
        "headline": "Results suggest moderate reasoning and a warm, cooperative style.",
        "key_takeaways": [
            "A warm style relates to the Critical relationship priority.",
            "Worth exploring: how numbers-based proposals are built.",
            "Not covered: initiative and ownership.",
        ],
        "executive_summary": "The candidate completed one assessment in each category.",
        "priority_coverage": [
            _coverage("cap_initiative", "critical", False),
            _coverage("cap_relationships", "critical", True),
            _coverage("cap_analytical", "important", True),
            _coverage("cap_composure", "important", False),
        ],
        "role_alignment": [],
        "competency_breakdown": _breakdown(),
        "category_summaries": [
            {"category": "Cognitive", "summary": "Reasoning results are in the moderate band."},
        ],
        "strengths": ["A warm style may support client relationships.",
                      "High fairness relates to confidential pricing."],
        "areas_to_explore": ["May benefit from templates for data-heavy proposals.",
                             "May prefer cooperation over persuasion in negotiations."],
        "work_environment_notes": [],
        "interview_focus_areas": [
            *interview_items(2),
            {
                "topic": "Driving your own pipeline",
                "linked_to": "Priority: Initiative and ownership (Critical), not assessed",
                "why": "Initiative was not measured, and the role depends on pursuing leads.",
                "questions": ["Tell me about a time you pursued a new opportunity without being asked."],
                "listen_for": "What they noticed, the steps they took, and the result.",
            },
        ],
        "verify_separately": ["Initiative and ownership (not assessed)"],
        "support_suggestions": [],
        "reliability_notes": ["Based on three assessments, one per category."],
    }


def full_narrative() -> dict:
    """A Plan B narrative that passes every v6 full-tier check."""
    rows = [("cap_relationships", "critical"), ("cap_analytical", "important")]
    data = essentials_narrative()
    data.update(
        {
            "priority_coverage": [_coverage(k, i, True) for k, i in rows],
            "role_alignment": [_alignment(k, i) for k, i in rows],
            "strengths": ["Strength one.", "Strength two.", "Strength three."],
            "areas_to_explore": ["May prefer one.", "May prefer two.", "May prefer three."],
            "work_environment_notes": ["An independent role may suit them.", "Busy peaks may suit them."],
            "support_suggestions": ["Provide a proposal template."],
            "interview_focus_areas": interview_items(4),
        }
    )
    return data


def _run(narratives, *, tier, scores=ESSENTIALS_SCORES, jd="Job title\nSales executive"):
    """Run the synthesis with a stub that returns ``narratives`` in order."""
    queue = [json.dumps(item) for item in narratives]
    calls = {"n": 0, "prompts": []}

    def complete(prompt: str) -> str:
        calls["prompts"].append(prompt)
        index = min(calls["n"], len(queue) - 1)
        calls["n"] += 1
        return queue[index]

    result = score_against_jd_with_model(
        job_description=jd,
        candidate_name="Pat",
        package_title="Pkg",
        evidence=[],
        assessment_scores=scores,
        target_role="Business Development Executive",
        report_tier=tier,
        complete=complete,
    )
    return result[0], calls


# ── Report tier from the plan ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("plan", "tier"),
    [("A", "essentials"), ("a", "essentials"), ("B", "full"), ("C", "full"), (None, "full"), ("Z", "full")],
)
def test_report_tier_comes_from_the_plan(plan, tier):
    assert report_tier_for_plan(plan) == tier


def test_report_tier_ignores_how_many_assessments_were_completed():
    # A Plan B candidate who finished three assessments still gets the full tier.
    plan_b = SimpleNamespace(report_plan="B", assessments_completed=3)
    plan_a = SimpleNamespace(report_plan="A", assessments_completed=7)
    assert report_tier_for_package(plan_b) == "full"
    assert report_tier_for_package(plan_a) == "essentials"
    assert report_tier_for_package(None) == "full"
    assert normalize_report_plan("") == "B"


# ── Prompt text (v6 sections 2 and 3) ────────────────────────────────────────


def _doc_blocks() -> tuple[str, str]:
    text = _DOC.read_text(encoding="utf-8")
    blocks = text.split("```text\n")
    body = blocks[1].split("\n```")[0]
    note = blocks[2].split("\n```")[0].split("\n", 1)[1]
    return body, note


def test_system_instruction_is_v6_verbatim_then_rules_then_jd_note():
    body, note = _doc_blocks()
    instruction = jd_prompt.SYSTEM_INSTRUCTION
    assert instruction.startswith(body)
    assert instruction.index(UNTRUSTED_DATA_RULES) > instruction.index(body)
    assert instruction.rstrip().endswith(note.rstrip())
    assert instruction.index(note) > instruction.index(UNTRUSTED_DATA_RULES)
    assert jd_prompt.PROMPT_VERSION == "mindq-report-v6"
    # No v5 wording survives.
    assert "Never write interview questions" not in instruction
    assert "3-5 topics worth exploring" not in instruction


def test_user_prompt_carries_the_tier_and_fences_the_job_description():
    jd = "Job title\nSales executive\n" + "x" * 9000
    prompt = jd_prompt.build_user_prompt(
        report_tier="essentials",
        target_role="",
        job_description=jd,
        candidate_name="Pat",
        package_title="Sales pack",
        assessment_scores_json="[]",
        evidence_json="[]",
    )
    assert prompt.startswith(
        "Write the MindQ Report narrative for this candidate.\n\nReport tier: essentials\n"
        "Target role: Sales pack\nPackage: Sales pack\n"
    )
    block = prompt.split('kind="job_description"', 1)[1].split("</candidate_response_data", 1)[0]
    assert "Sales executive" in block
    assert "x" * 8001 not in block
    assert jd_prompt.MAX_JOB_DESCRIPTION_PROMPT_CHARS == 8000


def test_synthesis_sends_the_tier_set_by_code():
    _narrative, calls = _run([essentials_narrative()], tier="essentials")
    assert "Report tier: essentials" in calls["prompts"][0]


# ── Tier checks (v6 section 5) ───────────────────────────────────────────────


def test_valid_essentials_report_passes_first_time_and_trims_subscale_notes():
    narrative, calls = _run([essentials_narrative()], tier="essentials")
    assert calls["n"] == 1
    notes = {item.assessment_key: item.subscale_notes for item in narrative.competency_breakdown}
    assert notes["A1"] == []  # never for CogniCheck
    assert [n.subscale_key for n in notes["A2"]] == ["fairness", "sincerity"]  # at most two


def test_valid_full_report_passes_first_time():
    narrative, calls = _run([full_narrative()], tier="full")
    assert calls["n"] == 1
    assert [row.capability_key for row in narrative.role_alignment] == [
        "cap_relationships",
        "cap_analytical",
    ]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("role_alignment", [_alignment("cap_relationships", "critical")]),
        ("work_environment_notes", ["Not allowed on essentials."]),
        ("support_suggestions", ["Not allowed on essentials."]),
        ("strengths", ["One.", "Two.", "Three.", "Four.", "Five."]),
        ("interview_focus_areas", interview_items(6)),
    ],
)
def test_essentials_tier_violations_retry_once_then_fail(field, value):
    bad = {**essentials_narrative(), field: value}
    with pytest.raises(JdScoringUnavailable, match="tier_check_failed"):
        _run([bad], tier="essentials")


def test_essentials_needs_an_interview_item_for_each_untested_critical_priority():
    bad = essentials_narrative()
    bad["interview_focus_areas"] = interview_items(3)
    with pytest.raises(JdScoringUnavailable, match="untested_critical_without_interview=cap_initiative"):
        _run([bad], tier="essentials")


def test_tier_failure_is_retried_and_a_good_second_answer_is_used():
    bad = {**essentials_narrative(), "support_suggestions": ["Not allowed."]}
    narrative, calls = _run([bad, essentials_narrative()], tier="essentials")
    assert calls["n"] == 2
    assert narrative.support_suggestions == []


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("work_environment_notes", []),
        ("interview_focus_areas", interview_items(3)),
        ("role_alignment", [_alignment("cap_relationships", "critical")]),
    ],
)
def test_full_tier_violations_fail(field, value):
    bad = {**full_narrative(), field: value}
    with pytest.raises(JdScoringUnavailable, match="tier_check_failed"):
        _run([bad], tier="full")


def test_assessed_flags_follow_the_mapping_table():
    assert assessed_capabilities(ESSENTIALS_SCORES) == {
        "cap_analytical",  # cognicheck
        "cap_integrity",  # hexaco_hh
        "cap_collaboration",  # ipip_ipc
        "cap_influence",
        "cap_relationships",
    }


def test_wrong_assessed_flag_is_retried_then_corrected_by_code():
    wrong = essentials_narrative()
    wrong["priority_coverage"][1]["assessed"] = False  # relationships *was* assessed
    narrative, calls = _run([wrong], tier="essentials")
    assert calls["n"] == 2
    flags = {item.capability_key: item.assessed for item in narrative.priority_coverage}
    assert flags["cap_relationships"] is True
    assert flags["cap_initiative"] is False


# ── Word and interview-question checks ───────────────────────────────────────


def _with_question(text: str) -> dict:
    data = essentials_narrative()
    data["interview_focus_areas"] = copy.deepcopy(data["interview_focus_areas"])
    data["interview_focus_areas"][0]["questions"] = [text]
    return data


@pytest.mark.parametrize(
    "question",
    [
        "How did your personality test results compare with your manager's view?",
        "How do you manage stress at home with children?",
        "What did the assessment say about your scores?",
    ],
)
def test_question_check_flags_assessment_and_personal_topics(question):
    hits = find_question_matches(_with_question(question))
    assert hits and all(hit.severity == "question" for hit in hits)
    assert hits[0].field == "interview_focus_areas[0].questions[0]"


def test_question_check_only_reads_questions():
    data = essentials_narrative()
    data["interview_focus_areas"][0]["why"] = "The results suggest a test is worth it."
    assert find_question_matches(data) == []


def test_flagged_question_retries_once_then_holds_only_that_section():
    bad = _with_question("Tell me about your health and family.")
    with pytest.raises(HeldForReviewError) as info:
        _run([bad], tier="essentials")
    held = info.value.narrative
    assert held.held_sections == ["interview_focus_areas"]
    assert held.executive_summary == bad["executive_summary"]
    client_copy = held.without_held_sections()
    assert client_copy.interview_focus_areas == []
    assert client_copy.strengths == bad["strengths"]


def test_flagged_question_fixed_on_retry_is_accepted():
    bad = _with_question("What did your test results show?")
    narrative, calls = _run([bad, essentials_narrative()], tier="essentials")
    assert calls["n"] == 2
    assert "results" not in narrative.interview_focus_areas[0].questions[0]
    assert 'used the word "test"' in calls["prompts"][1] or 'used the word "result' in calls["prompts"][1]


def test_watch_word_in_the_job_description_is_allowed_without_retry():
    data = essentials_narrative()
    data["areas_to_explore"] = ["May approach cold calling more reservedly.", "May prefer templates."]
    _narrative, calls = _run([data], tier="essentials", jd="Work involves: Cold calling new clients")
    assert calls["n"] == 1


def test_watch_word_not_in_the_job_description_retries_once_then_is_accepted():
    data = essentials_narrative()
    data["areas_to_explore"] = ["May seem cold with new clients.", "May prefer templates."]
    narrative, calls = _run([data], tier="essentials")
    assert calls["n"] == 2
    assert narrative.held_sections == []


def test_linked_to_is_hr_wording_and_not_scanned():
    data = essentials_narrative()
    data["interview_focus_areas"][0]["linked_to"] = "Typical challenge: Aggressive targets"
    assert find_wording_matches(data) == []


# ── HTTP payload mapping ─────────────────────────────────────────────────────


def test_payload_drops_pre_v6_interview_strings_and_bad_coverage_rows():
    items = interview_focus_for_report(["Legacy string", *interview_items(1), {"topic": "x"}])
    assert [item.topic for item in items] == ["Prioritising shifting work"]
    coverage = priority_coverage_for_report(
        [_coverage("cap_initiative", "critical", False), {"capability_key": "nope"}, "text"]
    )
    assert [row.capability_key for row in coverage] == ["cap_initiative"]


def test_narrative_without_held_sections_blanks_only_held_fields():
    narrative = ReportNarrative.model_validate(
        {**essentials_narrative(), "held_sections": ["executive_summary", "strengths"]}
    )
    visible = narrative.without_held_sections()
    assert visible.executive_summary == ""
    assert visible.strengths == []
    assert visible.areas_to_explore == narrative.areas_to_explore


# ── Rendered layouts (PDF template) ──────────────────────────────────────────

FOOTER = (
    "This is an auto-generated MindQ report. It is confidential and prepared for the named "
    "client only. It cannot be reproduced, edited or redistributed without the written consent "
    "of MindQ (Pvt.) Ltd. It must not be entered into other automated tools to make decisions "
    "about candidates."
)
FIT = (
    "This assessment is not an indication of whether the candidate is a good fit. This report is "
    "merely an analysis of assessment results. You need to conduct the necessary interviews to "
    "decide whether the candidate is the ideal candidate."
)
RESPONSIBLE = (
    "This report is one input to be considered alongside the candidate's CV, interviews and "
    "references. It contains no hiring recommendation, fit score or ranking. Results reflect "
    "self-description and short tasks completed at one point in time, and they do not predict "
    "future behaviour. Candidates who need adjustments to take the assessments should be "
    "accommodated."
)
LABEL = (
    "The labels in this section describe how the assessment results align with what the job "
    "asks. They are not scores, and they are not a pass or fail."
)
INTERVIEW = (
    "These are suggested questions for a structured, job-related interview. Ask every candidate "
    "for this role the same core questions, and do not discuss assessment results with the "
    "candidate during the interview."
)
COVERAGE = (
    "This report is based on one assessment from each category. Priorities marked \"Not "
    "assessed\" were not measured and are included in the interview focus areas."
)


def _payload(narrative: dict, tier: str, **extra) -> dict:
    breakdown = [
        {"category": "Cognitive", "assessment_name": "CogniCheck", "score": 56, "band": "Moderate",
         "performance_summary": "Reasoning sits in the moderate band.",
         "role_relevance": "Relevant to numbers-based proposals."},
        {"category": "Personality", "assessment_name": "Honesty-Humility", "score": 52,
         "band": "Moderate",
         "subscales": [{"name": "Fairness", "position_pct": 70, "band": "High"},
                       {"name": "Modesty", "position_pct": 40, "band": "Moderate"}],
         "subscale_notes": [{"subscale_key": "fairness", "note": "High fairness relates to pricing."}]},
    ]
    data = {
        "candidate_id": "00000000-0000-0000-0000-000000000001",
        "candidate_full_name": "Sample Candidate",
        "candidate_email": "candidate@example.com",
        "target_role": "Business Development Executive",
        "company_name": "Acme",
        "synthesis_status": "ok",
        "report_tier": tier,
        "total_assessments_completed": 2,
        **narrative,
        "competency_breakdown": breakdown,
        "role_alignment": [
            {**row, "alignment_label": "Results partly align"} for row in narrative["role_alignment"]
        ],
        "custom_questions": [],
    }
    data.update(extra)
    return data


def _text(html: str) -> str:
    body = html[html.index("<body") :]
    return " ".join(re.sub(r"<[^>]+>", " ", body).replace("&#34;", '"').replace("&#39;", "'").split())


def test_essentials_layout_sections_and_fixed_blocks():
    html = ReportService.render_report_html(_payload(essentials_narrative(), "essentials"))
    text = _text(html)
    for block in (FOOTER, FIT, RESPONSIBLE, INTERVIEW, COVERAGE):
        assert block in text
    assert "Essentials report" in text
    assert 'aria-label="Role alignment"' not in html
    assert LABEL not in text
    assert 'aria-label="Work environment notes"' not in html
    assert 'aria-label="Support suggestions"' not in html
    markers = ["Executive summary", "Priority coverage", "Results by assessment", "Strengths",
               "Interview focus areas", INTERVIEW, "Verify separately", "Reliability notes",
               "Responsible use"]
    positions = [text.index(marker) for marker in markers]
    assert positions == sorted(positions)
    # Coverage pills and the dashed not-assessed chip on an untested priority.
    assert "mq-pill-not-assessed" in html and "mq-pill-assessed" in html
    assert "mq-ifa-link-not-assessed" in html
    # Interview card parts, questions in quotes, badges from the layout.
    assert "&ldquo;Tell me about a time you pursued a new opportunity without being asked.&rdquo;" in html
    assert "Listen for:" in text and "Why: " in text
    assert '<span class="mq-badge">New</span>' in html
    assert '<span class="mq-badge">Updated</span>' in html
    # performance_summary + role_relevance print together; trait modules show notes.
    assert "Reasoning sits in the moderate band. Relevant to numbers-based proposals." in text
    assert "High fairness relates to pricing." in text


def test_full_layout_sections_and_fixed_blocks():
    html = ReportService.render_report_html(_payload(full_narrative(), "full"))
    text = _text(html)
    for block in (FOOTER, FIT, RESPONSIBLE, LABEL, INTERVIEW):
        assert block in text
    assert COVERAGE not in text
    assert 'aria-label="Priority coverage"' not in html
    assert "Full report" in text
    markers = ["Executive summary", "Role alignment", LABEL, "Results by assessment",
               "Work environment notes", "Interview focus areas", INTERVIEW,
               "Support suggestions", "Verify separately", "Reliability notes", "Responsible use"]
    positions = [text.index(marker) for marker in markers]
    assert positions == sorted(positions)


def test_held_section_prints_the_placeholder():
    narrative = {**essentials_narrative(), "interview_focus_areas": [], "held_sections": ["interview_focus_areas"]}
    text = _text(ReportService.render_report_html(_payload(narrative, "essentials")))
    assert HELD_SECTION_TEXT == "This section is being prepared by the MindQ team"
    assert HELD_SECTION_TEXT in text
    assert INTERVIEW in text


def test_v6_cards_never_split_across_a4_pages():
    html = ReportService.render_report_html(_payload(essentials_narrative(), "essentials"))
    css = re.sub(r"\s+", " ", re.search(r"<style>(.*?)</style>", html, re.S).group(1))
    avoid = re.search(r"([^{}]*\.mq-ifa-card[^{}]*)\{[^{}]*break-inside: avoid;", css)
    assert avoid, "interview cards must not split across pages"
    for selector in (".mq-coverage-row", ".mq-note", ".mq-subscale-note", ".mq-dot-list li"):
        assert selector in avoid.group(1)
    heading = re.search(r"([^{}]*\.mq-ifa-top[^{}]*)\{[^{}]*break-after: avoid;", css)
    assert heading, "an interview card heading never ends a page"
    assert "size: A4 portrait;" in css


def test_report_copy_has_no_ai_marketing_wording():
    template = (Path(__file__).resolve().parents[1] / "app" / "templates" / "report.html").read_text(
        encoding="utf-8"
    )
    visible = re.sub(r"<style>.*?</style>", " ", template, flags=re.S)
    visible = re.sub(r"\{#.*?#\}", " ", visible, flags=re.S)
    visible = re.sub(r"\{[{%].*?[%}]\}", " ", visible, flags=re.S)
    visible = re.sub(r"<[^>]+>", " ", visible)
    assert not re.search(r"\bAI\b|artificial intelligence", visible, re.IGNORECASE)
