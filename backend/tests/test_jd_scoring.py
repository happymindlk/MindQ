import json
import logging
import re
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import String, Uuid, inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.prompts.jd_scoring import PROMPT_VERSION, SYSTEM_INSTRUCTION, build_user_prompt
from app.services import gemini_client
from app.schemas.jd_evaluation import ReportNarrative
from app.services.jd_scoring import (
    BANNED_LANGUAGE_ERROR,
    EVAL_STATUS_FAILED,
    EVAL_STATUS_OK,
    HeldForReviewError,
    ModelText,
    build_evidence,
    crt_reasoning,
    evaluation_is_ok,
    find_banned_matches,
    find_banned_words,
    hash_job_description,
    parse_evaluation_json,
    resolve_job_description,
    SYNTHESIS_MAX_ATTEMPTS,
    SYNTHESIS_THINKING_BUDGET,
    SYNTHESIS_TIMEOUT_MS,
    complete_with_gemini,
    score_against_jd,
    score_against_jd_with_model,
    synthesis_cache_key,
    JdScoringService,
)
from app.services.report_service import ReportService
from app.services.report_synthesis import ModuleOutcome
from tests.v6_fixtures import coverage_for, interview_items

# Temporary alias so older local helpers keep compiling during migration.
ReportSynthesis = ReportNarrative


def _assessment(questions, title="Math"):
    return SimpleNamespace(id=uuid4(), title=title, questions=questions)


LEAKY_MCQ = {
    "id": "q1",
    "text": "What is 2+2?",
    "type": "mcq",
    "options": ["3", "4"],
    "correct_answer": "4",
    "is_correct": True,
}

VALID_SYNTHESIS = {
    "headline": "Results align with the role's analytical priorities and leave composure to explore.",
    "key_takeaways": [
        "Strong alignment with analytical thinking priorities.",
        "May prefer clearer guidance when priorities shift.",
        "Treat self-report results as supporting evidence only.",
    ],
    "executive_summary": "Solid quantitative reasoning with thin written evidence.",
    "role_alignment": [
        {
            "capability_key": "cap_analytical",
            "capability_label": "Analytical thinking and problem solving",
            "importance": "critical",
            "alignment": "results_strongly_align",
            "confidence": "high",
            "evidence": "CogniCheck band wording supports strong analytical performance for this role.",
        }
    ],
    "strengths": [
        "Accurate numerical reasoning under time pressure.",
        "Applies structured logic when solving work problems.",
        "Shows awareness of expected workplace conduct on judgment items.",
    ],
    "areas_to_explore": [
        "May take longer to commit when information is incomplete.",
        "May prefer clearer guidance when priorities shift.",
        "May benefit from checking how they handle fast-paced change.",
    ],
    "work_environment_notes": [
        "May settle well in roles with clear analytical ownership.",
        "May prefer steady collaboration over constant switching.",
    ],
    "interview_focus_areas": interview_items(4),
    "verify_separately": ["Required SQL experience"],
    "support_suggestions": ["Pair on first complex analytical delivery"],
    "reliability_notes": ["Open-ended evidence is thin for this package."],
    "competency_breakdown": [
        {
            "assessment_key": "A1",
            "assessment_name": "Math",
            "performance_summary": "Scored 80%, indicating strong numerical reasoning.",
            "role_relevance": "Supports the analytical demands of the target role.",
            "subscale_notes": [],
        }
    ],
    "category_summaries": [
        {
            "category": "Cognitive",
            "summary": "Strong quantitative reasoning for the role. Applies structured logic consistently.",
        }
    ],
}
VALID_SYNTHESIS["priority_coverage"] = coverage_for(
    VALID_SYNTHESIS["role_alignment"], assessed=False
)
# For service tests whose outcomes include a CogniCheck result (cap_analytical
# is then assessed, per the v6 mapping table).
VALID_SYNTHESIS_ASSESSED = {
    **VALID_SYNTHESIS,
    "priority_coverage": coverage_for(VALID_SYNTHESIS["role_alignment"], assessed=True),
}

LEGACY_FIT = {
    "overall_fit": 72,
    "summary": "Solid quantitative fit with thin written evidence.",
    "strengths": ["Accurate MCQ performance"],
    "risks": ["No open-ended depth"],
    "hiring_recommendation": "consider",
    "competencies": [{"name": "Quantitative", "score": 80}],
}


def _prompt(**overrides):
    kwargs = {
        "target_role": "Backend Engineer",
        "job_description": "Backend engineer",
        "candidate_name": "Pat",
        "package_title": "Eng pack",
        "assessment_scores_json": '[{"assessment_key":"A1","score":80}]',
        "evidence_json": '{"title":"Math"}',
        "report_tier": "full",
    }
    kwargs.update(overrides)
    return build_user_prompt(**kwargs)


def test_prompt_does_not_embed_json_schema():
    assert '"type": "object"' not in SYSTEM_INSTRUCTION
    assert "properties" not in SYSTEM_INSTRUCTION
    prompt = _prompt()
    assert "Backend engineer" in prompt
    assert "Pat" in prompt
    assert '"type": "object"' not in prompt
    assert "required" not in prompt
    assert "interview_questions" not in SYSTEM_INSTRUCTION


@pytest.mark.parametrize(
    "instruction",
    [
        "No hiring decision. Never recommend hiring, rejecting, advancing or holding a candidate.",
        "Each is a topic worth understanding better for this job, written as a work tendency",
        "cognicheck: 16 timed reasoning questions. The total is the only result.",
        "category_summaries: one entry per psychometric category (Cognitive, Personality, Behavioral) present in assessment_scores",
        "job_description is HR-supplied text shown inside an untrusted_data block.",
        "10. A missing assessment is never evidence.",
        "- essentials (Plan A, one assessment per category): the report is shorter and says plainly what was not covered.",
        "- listen_for: one sentence describing the kind of evidence a well-supported answer would contain",
        "Do not describe the candidate with these words: emotional, emotionally, nervous, anxiety, fragile, weak, cold, aggressive, fail, failed, high risk.",
        'never "emotional stability" or anything with "emotional".',
    ],
)
def test_system_instruction_contains_required_directives_verbatim(instruction):
    assert instruction in SYSTEM_INSTRUCTION


def test_prompt_includes_target_role_and_score_table():
    prompt = _prompt()
    assert "Target role: Backend Engineer" in prompt
    assert '"assessment_key":"A1"' in prompt
    assert "job_description (HR-supplied questions and answers):" in prompt


def test_prompt_falls_back_to_package_title_without_role():
    assert "Target role: Eng pack" in _prompt(target_role="  ")


def test_prompt_version_is_report_synthesis():
    assert PROMPT_VERSION == "mindq-report-v6"


def test_build_evidence_strips_answer_keys():
    assessment = _assessment([LEAKY_MCQ])
    progress = SimpleNamespace(
        assessment_id=assessment.id, status="COMPLETED", score=100
    )
    response = SimpleNamespace(
        assessment_id=assessment.id, question_id="q1", response={"answer": "4"}
    )
    evidence = build_evidence([assessment], [progress], [response])
    dumped = json.dumps(evidence)
    assert "correct_answer" not in dumped
    assert "is_correct" not in dumped
    assert evidence[0]["mcq"][0]["selected"] == "4"
    assert evidence[0]["mcq_score"] == 100.0


def test_build_evidence_stringifies_nested_answer_objects():
    assessment = _assessment(
        [{"id": "q1", "text": "Explain", "type": "open", "correct_answer": "secret"}]
    )
    progress = SimpleNamespace(assessment_id=assessment.id, status="COMPLETED", score=None)
    response = SimpleNamespace(
        assessment_id=assessment.id,
        question_id="q1",
        response={"answer": {"correct_answer": "nested-should-not-abort"}},
    )
    evidence = build_evidence([assessment], [progress], [response])
    dumped = json.dumps(evidence)
    assert "secret" not in dumped
    # Nested payload is text, not a leaked key field.
    score_against_jd(
        job_description="Role",
        candidate_name="Pat",
        package_title="Pkg",
        evidence=evidence,
        complete=lambda _p: json.dumps(VALID_SYNTHESIS),
    )


def test_score_against_jd_rejects_leaked_key_fields():
    with pytest.raises(RuntimeError, match="leaked"):
        score_against_jd(
            job_description="Role",
            candidate_name="Pat",
            package_title="Pkg",
            evidence=[{"correct_answer": "4"}],
            complete=lambda _prompt: json.dumps(VALID_SYNTHESIS),
        )


def test_score_against_jd_allows_correct_answer_in_prose():
    result = score_against_jd(
        job_description="Role",
        candidate_name="Pat",
        package_title="Pkg",
        evidence=[
            {
                "title": "Coding",
                "open_ended": [
                    {
                        "question": "Write a checker",
                        "answer": "def is_correct(x): return x == correct_answer",
                    }
                ],
            }
        ],
        complete=lambda _prompt: json.dumps(VALID_SYNTHESIS),
    )
    assert result.executive_summary.startswith("Solid quantitative")


def test_score_against_jd_parses_structured_output():
    captured = {}

    def complete(prompt: str) -> str:
        captured["prompt"] = prompt
        return json.dumps(VALID_SYNTHESIS)

    result = score_against_jd(
        job_description="Backend engineer. Python, Postgres.",
        candidate_name="Pat",
        package_title="Eng pack",
        evidence=[{"title": "Math", "mcq_score": 80, "mcq": [], "open_ended": [], "likert": []}],
        assessment_scores=[
            {"assessment_key": "A1", "assessment_name": "Math", "category": "Cognitive", "score": 80.0}
        ],
        target_role="Backend Engineer",
        complete=complete,
    )
    assert result.summaries_by_key() == {
        "A1": "Scored 80%, indicating strong numerical reasoning."
    }
    assert "correct_answer" not in captured["prompt"]
    assert "Backend engineer" in captured["prompt"]
    assert '"category": "Cognitive"' in captured["prompt"]


def test_score_against_jd_logs_missing_assessment_summaries(caplog):
    result = score_against_jd(
        job_description="Role",
        candidate_name="Pat",
        package_title="Pkg",
        evidence=[],
        assessment_scores=[
            {"assessment_key": "A1", "assessment_name": "Math", "category": "Cognitive", "score": 80.0},
            {"assessment_key": "A2", "assessment_name": "SQL", "category": "Technical", "score": 40.0},
        ],
        complete=lambda _p: json.dumps(VALID_SYNTHESIS),
    )
    assert "A2" not in result.summaries_by_key()
    assert "report_synthesis_missing_summaries" in caplog.text


def test_parse_evaluation_json_strips_markdown_fences():
    fenced = "```json\n" + json.dumps(VALID_SYNTHESIS) + "\n```"
    result = parse_evaluation_json(fenced)
    assert result.strengths[0] == "Accurate numerical reasoning under time pressure."


def test_malformed_gemini_json_raises():
    with pytest.raises(Exception):
        score_against_jd(
            job_description="Role",
            candidate_name="Pat",
            package_title="Pkg",
            evidence=[{"title": "Math"}],
            complete=lambda _p: "not-json",
        )


def test_synthesis_drops_hallucinated_fit_and_recommendation():
    hallucinated = {
        **VALID_SYNTHESIS,
        "overall_fit": 91,
        "hiring_recommendation": "strong_hire",
        "interview_questions": ["Tell me about yourself."],
    }
    dumped = ReportNarrative.model_validate(hallucinated).model_dump()
    assert "overall_fit" not in dumped
    assert "hiring_recommendation" not in dumped
    assert "areas_to_explore" in dumped
    assert "risks_and_antipatterns" not in dumped


def test_synthesis_without_category_summaries_still_validates():
    legacy = {k: v for k, v in VALID_SYNTHESIS.items() if k != "category_summaries"}
    result = ReportNarrative.model_validate(legacy)
    assert result.category_summaries == []
    assert result.summaries_by_category() == {}


def test_category_summaries_first_occurrence_wins_and_rejects_technical():
    result = ReportNarrative.model_validate(
        {
            **VALID_SYNTHESIS,
            "category_summaries": [
                {"category": "Cognitive", "summary": "  First   summary. "},
                {"category": "Cognitive", "summary": "Second summary."},
            ],
        }
    )
    assert result.summaries_by_category() == {"Cognitive": "First summary."}
    with pytest.raises(ValidationError):
        ReportNarrative.model_validate(
            {**VALID_SYNTHESIS, "category_summaries": [{"category": "Technical", "summary": "Nope."}]}
        )


def test_synthesis_requires_executive_summary():
    with pytest.raises(ValidationError):
        ReportNarrative.model_validate({**VALID_SYNTHESIS, "executive_summary": ""})


def test_legacy_jd_fit_payload_is_not_a_valid_synthesis():
    with pytest.raises(ValidationError):
        ReportNarrative.model_validate(LEGACY_FIT)


def test_multi_sentence_performance_summary_is_truncated_to_one():
    payload = {
        **VALID_SYNTHESIS,
        "competency_breakdown": [
            {
                "assessment_key": "A1",
                "assessment_name": "Math",
                "performance_summary": "Scored 3.5 out of 5 on reasoning. Recommend hire.",
                "role_relevance": "Supports analytical work on the role.",
            }
        ],
    }
    result = ReportNarrative.model_validate(payload)
    assert result.competency_breakdown[0].performance_summary == (
        "Scored 3.5 out of 5 on reasoning."
    )


def test_find_banned_words_detects_phrases():
    assert find_banned_words({"areas_to_explore": ["This is a red flag for the role."]}) == [
        "red flag"
    ]
    assert find_banned_words({"headline": "Results partly align with priorities."}) == []
    # Watch-list words are not hard rejects.
    assert find_banned_words({"executive_summary": "Shows emotional composure."}) == []


def test_find_banned_matches_includes_field_and_snippet():
    prose = (
        "The candidate demonstrates dishonest answers when describing "
        "stakeholder conflict under pressure."
    )
    hits = find_banned_matches({"executive_summary": prose})
    assert len(hits) == 1
    assert hits[0].field == "executive_summary"
    assert hits[0].match == "dishonest"
    assert "demonstrates dishonest answers when describing" in hits[0].context
    assert len(hits[0].context) <= len(prose)

    list_hits = find_banned_matches(
        {"strengths": ["Solid analytical depth.", "Shows a red flag under ambiguity."]}
    )
    assert list_hits[0].field == "strengths[1]"
    assert list_hits[0].match == "red flag"


def test_hard_list_retries_once_then_holds_with_placeholder_summary():
    calls = {"n": 0}
    banned = {
        **VALID_SYNTHESIS,
        "areas_to_explore": [
            "This is a red flag for shifting priorities.",
            "May prefer clearer guidance when priorities shift.",
            "May take longer to commit when information is incomplete.",
        ],
    }

    def complete(prompt: str) -> str:
        calls["n"] += 1
        if "Your previous output broke these rules" in prompt:
            assert '"red flag" in areas_to_explore[0]' in prompt
        return json.dumps(banned)

    with pytest.raises(HeldForReviewError) as exc:
        score_against_jd_with_model(
            job_description="Role",
            candidate_name="Pat",
            package_title="Pkg",
            evidence=[],
            assessment_scores=[
                {
                    "assessment_key": "A1",
                    "assessment_name": "Math",
                    "category": "Cognitive",
                    "score": 80.0,
                }
            ],
            complete=complete,
        )
    # Initial attempt + one combined correction rewrite.
    assert calls["n"] == 2
    assert BANNED_LANGUAGE_ERROR in str(exc.value)
    # v6 section 9.2: only the affected section is held; text is kept for review.
    assert exc.value.narrative.held_sections == ["areas_to_explore"]
    assert exc.value.narrative.strengths == VALID_SYNTHESIS["strengths"]


def _combined_case() -> dict:
    data = {
        **VALID_SYNTHESIS,
        "strengths": [*VALID_SYNTHESIS["strengths"]],
        "areas_to_explore": [
            "This is a red flag for shifting priorities.",
            "May be weak when priorities shift quickly.",
            "May take longer to commit when information is incomplete.",
        ],
    }
    return data


_ONE_SCORE = [
    {"assessment_key": "A1", "assessment_name": "Math", "category": "Cognitive", "score": 80.0}
]


def test_all_wording_issues_go_into_one_combined_rewrite():
    prompts: list[str] = []

    def complete(prompt: str) -> str:
        prompts.append(prompt)
        return json.dumps(_combined_case() if len(prompts) == 1 else VALID_SYNTHESIS)

    narrative, _model, _usage = score_against_jd_with_model(
        job_description="Role",
        candidate_name="Pat",
        package_title="Pkg",
        evidence=[],
        assessment_scores=_ONE_SCORE,
        complete=complete,
    )
    # Hard and watch words are fixed in ONE rewrite, not one call each.
    assert len(prompts) == 2
    retry = prompts[1]
    assert retry.count("Your previous output broke these rules") == 1
    assert '"red flag" in areas_to_explore[0]' in retry
    assert '"weak" in areas_to_explore[1]' in retry
    assert narrative.areas_to_explore == VALID_SYNTHESIS["areas_to_explore"]


def test_hard_word_left_after_the_combined_rewrite_holds_the_section():
    calls = {"n": 0}

    def complete(prompt: str) -> str:
        calls["n"] += 1
        return json.dumps(_combined_case())

    with pytest.raises(HeldForReviewError) as exc:
        score_against_jd_with_model(
            job_description="Role",
            candidate_name="Pat",
            package_title="Pkg",
            evidence=[],
            assessment_scores=_ONE_SCORE,
            complete=complete,
        )
    assert calls["n"] == 2
    assert exc.value.matches == ["red flag"]
    assert exc.value.narrative.held_sections == ["areas_to_explore"]


def test_watch_list_retries_once_then_accepts(caplog):
    calls = {"n": 0}
    watch = {
        **VALID_SYNTHESIS,
        "executive_summary": (
            "The candidate tends to show strong emotional intelligence when handling "
            "stakeholder conflict under pressure."
        ),
    }

    def complete(_prompt: str) -> str:
        calls["n"] += 1
        return json.dumps(watch)

    with caplog.at_level(logging.WARNING, logger="app.services.jd_scoring"):
        result, _model, _usage = score_against_jd_with_model(
            job_description="Role",
            candidate_name="Ada Lovelace",
            package_title="Pkg",
            evidence=[],
            assessment_scores=[
                {
                    "assessment_key": "A1",
                    "assessment_name": "Math",
                    "category": "Cognitive",
                    "score": 80.0,
                }
            ],
            complete=complete,
        )

    assert calls["n"] == 2
    assert "emotional" in result.executive_summary
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "report_synthesis_watch_word" in logged
    assert "report_synthesis_watch_word_accepted" in logged
    assert "field=executive_summary" in logged
    assert "match=emotional" in logged
    assert "Ada Lovelace" not in logged


def test_watch_list_skipped_when_word_in_job_description():
    calls = {"n": 0}
    watch = {
        **VALID_SYNTHESIS,
        "work_environment_notes": [
            "Role involves cold calling with external partners.",
            "Pace may suit structured prioritisation.",
        ],
    }

    def complete(_prompt: str) -> str:
        calls["n"] += 1
        return json.dumps(watch)

    result, _model, _usage = score_against_jd_with_model(
        job_description="Includes cold calling and aggressive targets.",
        candidate_name="Pat",
        package_title="Pkg",
        evidence=[],
        assessment_scores=[
            {
                "assessment_key": "A1",
                "assessment_name": "Math",
                "category": "Cognitive",
                "score": 80.0,
            }
        ],
        complete=complete,
    )
    assert calls["n"] == 1
    assert "cold calling" in result.work_environment_notes[0]


def test_wording_scan_skips_echoed_assessment_name():
    payload = {
        **VALID_SYNTHESIS,
        "competency_breakdown": [
            {
                "assessment_key": "A1",
                "assessment_name": "Unstable Systems Lab",
                "performance_summary": "Banded in the mid range on reasoning.",
                "role_relevance": "Supports analytical work on the role.",
            }
        ],
    }
    assert find_banned_words(payload) == []


def test_report_synthesis_hard_list_logs_field_and_context(caplog):
    prose = (
        "The candidate demonstrates dishonest answers when describing "
        "stakeholder conflict under pressure."
    )
    banned = {**VALID_SYNTHESIS, "executive_summary": prose}
    candidate_name = "Ada Lovelace"
    candidate_email = "ada@example.com"

    def complete(_prompt: str) -> str:
        return json.dumps(banned)

    with caplog.at_level(logging.WARNING, logger="app.services.jd_scoring"):
        with pytest.raises(HeldForReviewError):
            score_against_jd_with_model(
                job_description="Role",
                candidate_name=candidate_name,
                package_title="Pkg",
                evidence=[],
                assessment_scores=[
                    {
                        "assessment_key": "A1",
                        "assessment_name": "Math",
                        "category": "Cognitive",
                        "score": 80.0,
                    }
                ],
                complete=complete,
            )

    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "report_synthesis_wording_match severity=hard" in logged
    assert "field=executive_summary" in logged
    assert "match=dishonest" in logged
    assert "demonstrates dishonest answers when describing" in logged
    assert candidate_name not in logged
    assert candidate_email not in logged


@pytest.mark.asyncio
async def test_get_or_evaluate_skips_without_jd_or_role():
    evaluation, status = await JdScoringService.get_or_evaluate(
        None,
        candidate=SimpleNamespace(id=uuid4(), full_name="Pat"),
        package=SimpleNamespace(description="  ", title="", target_role=None),
        assessments=[],
        progresses=[],
        responses=[],
    )
    assert evaluation is None
    assert status == "skipped"


@pytest.mark.asyncio
async def test_get_or_evaluate_skips_without_completed_assessments():
    def complete(_prompt: str) -> str:
        raise AssertionError("no completed assessments must not call Gemini")

    evaluation, status = await JdScoringService.get_or_evaluate(
        None,
        candidate=SimpleNamespace(id=uuid4(), full_name="Pat"),
        package=SimpleNamespace(description="Ops lead", title="Ops", target_role="Ops"),
        assessments=[],
        progresses=[],
        responses=[],
        outcomes=[],
        complete=complete,
    )
    assert (evaluation, status) == (None, "skipped")


def test_resolve_job_description_prefers_description():
    pkg = SimpleNamespace(description=" Build ETL ", title="Analyst", target_role="Data")
    assert resolve_job_description(pkg) == "Build ETL"


def test_resolve_job_description_falls_back_to_role_then_title():
    with_role = SimpleNamespace(description="", title="Pack", target_role="Data Analyst")
    # v6 job description format: question line, then the answer.
    assert resolve_job_description(with_role) == "Job title\nData Analyst"
    title_only = SimpleNamespace(description=None, title="Junior Data Analyst", target_role=None)
    assert resolve_job_description(title_only) == "Job title\nJunior Data Analyst"
    assert resolve_job_description(None) == ""


def test_jd_hash_is_stable():
    assert hash_job_description("  Hello \n") == hash_job_description("Hello")


def _report(**overrides):
    report = {
        "candidate_id": str(uuid4()),
        "candidate_full_name": "Pat Doe",
        "candidate_email": "pat@example.com",
        "target_role": "Backend Engineer",
        "company_name": "Acme",
        "company_logo_url": None,
        "completed_at": None,
        "synthesis_status": "ok",
        "total_assessments_completed": 2,
        "category_averages": {"Cognitive": 80.0, "Technical": 62.5},
        "headline": "Results align with analytical priorities.",
        "key_takeaways": [
            "Strong analytical alignment.",
            "Explore composure under change.",
            "Weight self-report carefully.",
        ],
        "executive_summary": "Solid quantitative reasoning with thin written evidence.",
        "strengths": ["Accurate numerical reasoning."],
        "areas_to_explore": ["May take longer to commit when information is incomplete."],
        "competency_breakdown": [
            {
                "category": "Cognitive",
                "assessment_name": "Math",
                "score": 80.0,
                "performance_summary": "Scored 80%, indicating strong numerical reasoning.",
            }
        ],
        "category_summaries": [
            {"category": "Cognitive", "summary": "Strong quantitative pillar overall."}
        ],
        "custom_questions": [],
    }
    report.update(overrides)
    return report


def test_report_html_renders_synthesis_without_fit_or_recommendation():
    html = ReportService.render_report_html(_report())
    assert "Assessment Report" in html
    assert "MindQ Report - " in html
    assert "Solid quantitative reasoning" in html
    assert "62.5%" not in html
    assert "strong numerical reasoning" in html
    assert "Areas to explore" in html
    assert "Overall Fit" not in html
    assert "Recommendation" not in html
    assert "MCQ Score" not in html
    assert "Assess Pulse" not in html
    assert "AI " not in html
    assert "auto-generated MindQ report" in html
    assert "It is confidential and prepared for the named client only" in html
    assert "cannot be reproduced, edited or redistributed" in html
    assert "must not be entered into other automated tools" in html
    assert 'class="entity mq-entity">MindQ (Pvt.) Ltd.</span>' in html
    assert "Mind Queue" not in html
    assert "not an indication of whether the candidate is a good fit" in html
    assert "This report is merely an analysis of assessment results." in html
    assert "no hiring recommendation, fit score or ranking" in html
    assert "Strong quantitative pillar overall." in html
    assert 'font-family: "Bricolage Grotesque"' in html
    assert "max-width: 178mm" in html
    assert "mq-bar-fill" in html
    assert "mq-score-item" in html
    assert 'size: A4 portrait' in html
    assert "file:///" in html and "BricolageGrotesque-Regular.ttf" in html
    assert "mindq-mark-light.png" in html
    assert "running(mqfooter)" in html
    # Company address / support footer is email-only (not on reports).
    assert "support@mindqtalent.com" not in html
    assert "World Trade Center, Colombo 01" not in html


def test_report_html_omits_pillar_average_cards():
    html = ReportService.render_report_html(
        _report(category_averages={"Cognitive": 80.0, "Personality": 10.0, "Technical": 62.5})
    )
    assert "N/A" not in html
    assert "Personality" not in html
    assert "62.5%" not in html


def test_report_html_hides_company_name_when_logo_present(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(
        "app.services.report_service.settings",
        SimpleNamespace(r2_public_base="https://cdn.example.com", SUPABASE_URL=""),
    )
    html = ReportService.render_report_html(
        _report(
            company_name="Happy Mind",
            company_logo_url="https://cdn.example.com/logos/happy-mind.png",
        )
    )
    assert 'class="mq-client-name"' not in html
    assert "Happy Mind" not in html
    assert "https://cdn.example.com/logos/happy-mind.png" in html


def test_report_html_renders_mini_ipip_subscale_bars():
    html = ReportService.render_report_html(
        _report(
            competency_breakdown=[
                {
                    "category": "Personality",
                    "assessment_name": "Mini-IPIP",
                    "score": 70,
                    "performance_summary": "Pat completed Mini-IPIP (Extraversion Average).",
                    "subscales": [
                        {
                            "name": "Extraversion",
                            "position_pct": 60,
                            "band_label": "Average",
                        },
                        {"name": "Agreeableness", "mean": 5.0, "band_label": "High"},
                    ],
                }
            ],
            category_summaries=[],
        )
    )
    assert "Extraversion" in html
    assert "mq-bar-fill" in html
    assert "60%" not in html  # band text only beside bars
    assert "100%" in html
    assert "Pat completed Mini-IPIP" not in html


def test_report_html_skipped_synthesis():
    html = ReportService.render_report_html(
        _report(
            synthesis_status="skipped",
            headline="",
            key_takeaways=[],
            executive_summary="",
            strengths=[],
            areas_to_explore=[],
            competency_breakdown=[],
            category_averages={},
            total_assessments_completed=0,
        )
    )
    assert "needs a target role" in html
    assert "Competency scores are not available yet." in html


def test_build_evidence_includes_benchmark_rubric():
    assessment = _assessment(
        [
            {
                "id": "q1",
                "text": "Explain",
                "type": "open",
                "benchmark_rubric": "Mention latency and retries",
            }
        ]
    )
    progress = SimpleNamespace(assessment_id=assessment.id, status="COMPLETED", score=None)
    response = SimpleNamespace(
        assessment_id=assessment.id,
        question_id="q1",
        response={"answer": "Use retries with backoff"},
    )
    evidence = build_evidence([assessment], [progress], [response])
    assert evidence[0]["open_ended"][0]["benchmark_rubric"] == "Mention latency and retries"


LIKERT_ITEM = {"id": "l1", "text": "I take charge.", "type": "likert", "facet": "PA"}
COMPLETE_PROFILE = {
    "resolver": "ipip_ipc_v1",
    "version": "1.0.0",
    "status": "complete",
    "data": {
        "dominance": 2.0,
        "warmth": 0.0,
        "vector_length": 2.0,
        "angle_deg": 90.0,
        "style_code": "PA",
        "style_label": "Assured-Dominant",
        "octant_means": {"PA": 5.0},
    },
}


def _likert_evidence(derived_profile):
    assessment = _assessment([LIKERT_ITEM], title="Interpersonal")
    progress = SimpleNamespace(
        assessment_id=assessment.id,
        status="COMPLETED",
        score=None,
        derived_profile=derived_profile,
        facet_scores={"PA": {"mean": 5.0, "n": 1}},
    )
    response = SimpleNamespace(
        assessment_id=assessment.id, question_id="l1", response={"answer": 5}
    )
    return build_evidence([assessment], [progress], [response])


def test_complete_profile_replaces_raw_likert():
    evidence = _likert_evidence(COMPLETE_PROFILE)
    assert "likert" not in evidence[0]
    profile = evidence[0]["interpersonal_profile"]
    assert profile["resolver"] == "ipip_ipc_v1"
    assert profile["style_label"] == "Assured-Dominant"
    assert evidence[0]["facet_means"]["PA"]["mean"] == 5.0
    assert profile["dominance"] == 2.0
    score_against_jd(
        job_description="Team lead",
        candidate_name="Pat",
        package_title="Pkg",
        evidence=evidence,
        complete=lambda _p: json.dumps(VALID_SYNTHESIS),
    )


@pytest.mark.parametrize(
    "derived_profile",
    [
        None,
        {"resolver": "ipip_ipc_v1", "version": "1.0.0", "status": "insufficient_data",
         "data": {"missing_octants": ["NO"], "min_items": 3}},
        {"resolver": "ipip_ipc_v1", "status": "bogus"},
        "not-a-dict",
    ],
)
def test_non_complete_profile_falls_back_to_likert(derived_profile):
    evidence = _likert_evidence(derived_profile)
    assert "interpersonal_profile" not in evidence[0]
    assert "likert" not in evidence[0]
    assert evidence[0]["facet_means"] == {"PA": {"mean": 5.0, "n": 1}}


def test_prompt_marks_interpersonal_profile_authoritative():
    assert "interpersonal_profile" in SYSTEM_INSTRUCTION
    assert "pre-computed and authoritative" in SYSTEM_INSTRUCTION
    assert "Use display_name and describe the style neutrally" in SYSTEM_INSTRUCTION


SJT_ITEM = {
    "id": "s1",
    "text": "A report is due at 5 pm and you spot a data issue at 3 pm.",
    "type": "sjt",
    "facet": "Decision Making",
    "evaluated_competency": "Decision Making",
    "options": ["Say nothing", "Tell your manager and propose options", "Stay late", "Remove section"],
    "option_weights": [0, 3, 2, 1],
    "sme_rationale": "Escalating with options is best.",
}
# Mirrors production rows where the author pasted a quoted list into one answer box.
CRT_MALFORMED = {
    "id": "c1",
    "text": "A bat and a ball cost $1.10. The bat costs $1.00 more. Ball cost?",
    "type": "crt",
    "facet": "Cognitive Reflection",
    "match": "exact",
    "options": [],
    "accepted_answers": ['"5",   "5 cents",   "0.05",   ".05"'],
}
CRT_NUMERIC = {
    "id": "c2",
    "text": "5 machines, 5 minutes, 5 widgets. 100 machines for 100 widgets?",
    "type": "crt",
    "match": "numeric",
    "accepted_answers": ["5"],
}


def _module_evidence(questions, answers, title="Module"):
    assessment = _assessment(questions, title=title)
    progress = SimpleNamespace(assessment_id=assessment.id, status="COMPLETED", score=50)
    responses = [
        SimpleNamespace(assessment_id=assessment.id, question_id=qid, response={"answer": value})
        for qid, value in answers.items()
    ]
    return build_evidence([assessment], [progress], responses)[0]


@pytest.mark.parametrize(
    "answer, credit",
    [("Tell your manager and propose options", 1.0), ("Stay late", 0.67), ("Say nothing", 0.0)],
)
def test_build_evidence_includes_sjt_choice_competency_and_credit(answer, credit):
    entry = _module_evidence([SJT_ITEM], {"s1": answer}, title="Situational Judgment")
    assert entry["sjt"][0]["competency"] == "Decision Making"
    assert entry["sjt"][0]["credit"] == credit
    assert entry["sjt"][0]["theme"] == "Decision Making"
    assert "chosen_option" not in entry["sjt"][0]
    assert "credit_tier" in entry["sjt"][0]
    dumped = json.dumps(entry)
    assert "option_weights" not in dumped
    assert "sme_rationale" not in dumped
    assert "Escalating with options" not in dumped


def test_build_evidence_sjt_unanswered_has_no_choice_or_credit():
    entry = _module_evidence([SJT_ITEM], {})
    assert entry["sjt"][0]["credit"] is None
    assert entry["sjt"][0]["credit_tier"] is None


def test_build_evidence_sjt_without_weights_reports_null_credit():
    unweighted = {**SJT_ITEM, "option_weights": [1, 2]}
    entry = _module_evidence([unweighted], {"s1": "Stay late"})
    assert entry["sjt"][0]["credit"] is None


@pytest.mark.parametrize(
    "question, answer, reasoning",
    [
        (CRT_MALFORMED, ".05", "reflective"),
        (CRT_MALFORMED, "5 Cents", "reflective"),
        (CRT_MALFORMED, "10 cents", "intuitive"),
        (CRT_MALFORMED, "   ", "unanswered"),
        (CRT_NUMERIC, "5.0", "reflective"),
        (CRT_NUMERIC, "100", "intuitive"),
        (CRT_NUMERIC, "a lot", "other"),
    ],
)
def test_build_evidence_includes_crt_prompt_answer_and_reasoning(question, answer, reasoning):
    entry = _module_evidence([question], {question["id"]: answer}, title="CRT")
    assert entry["crt"] == [
        {"question": question["text"], "reasoning": reasoning}
    ]
    assert "answer" not in entry["crt"][0]
    dumped = json.dumps(entry)
    assert "accepted_answers" not in dumped
    assert '"5 cents"' not in dumped


def test_crt_reasoning_missing_answer_and_ungradable_key():
    assert crt_reasoning(CRT_NUMERIC, None) == "unanswered"
    assert crt_reasoning({**CRT_NUMERIC, "accepted_answers": []}, "5") == "ungraded"


def test_build_evidence_omits_sjt_crt_keys_for_other_modules():
    entry = _module_evidence([LEAKY_MCQ], {"q1": "4"})
    assert "sjt" not in entry
    assert "crt" not in entry


def test_sjt_crt_evidence_passes_leak_guard_end_to_end():
    entry = _module_evidence(
        [SJT_ITEM, CRT_MALFORMED], {"s1": "Stay late", "c1": "0.05"}, title="Mixed"
    )
    captured = {}

    def complete(prompt: str) -> str:
        captured["prompt"] = prompt
        return json.dumps(VALID_SYNTHESIS)

    score_against_jd(
        job_description="Ops lead",
        candidate_name="Pat",
        package_title="Pkg",
        evidence=[entry],
        complete=complete,
    )
    assert '"reasoning": "reflective"' in captured["prompt"]
    assert "chosen_option" not in captured["prompt"]
    assert "credit_tier" in captured["prompt"]


def test_prompt_explains_sjt_credit_and_crt_reasoning():
    assert "credit" in SYSTEM_INSTRUCTION
    assert "reflective" in SYSTEM_INSTRUCTION
    assert "intuitive" in SYSTEM_INSTRUCTION


class _Result:
    def __init__(self, row):
        self._row = row

    def scalars(self):
        return self

    def first(self):
        return self._row

    def scalar_one_or_none(self):
        return self._row


class _ClaimResult:
    """UPDATE ... RETURNING synthesis_attempt_count for the cost-drain cap."""

    def scalar_one_or_none(self):
        return 1


class FakeSession:
    """Minimal AsyncSession stand-in for get_or_evaluate persistence paths."""

    def __init__(self, existing=None, fail_commit=False):
        self.existing = existing
        self.added = []
        self.commits = 0
        self.rollbacks = 0
        self.fail_commit = fail_commit
        self.synthesis_claims = 0

    async def execute(self, stmt):
        # Synthesis-cap claim is an UPDATE; cache lookups are SELECTs.
        if getattr(stmt, "is_update", False):
            self.synthesis_claims += 1
            return _ClaimResult()
        return _Result(self.existing)

    def add(self, row):
        self.added.append(row)

    async def commit(self):
        if self.fail_commit:
            raise RuntimeError("db down")
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False


def _patch_write_session(monkeypatch, session: FakeSession) -> FakeSession:
    """Route evaluation writes through the same FakeSession used for reads."""
    monkeypatch.setattr("app.services.jd_scoring.SessionLocal", lambda: session)
    return session


def _outcomes(score: float = 80.0):
    return [
        ModuleOutcome(
            key="A1",
            id=uuid4(),
            title="Math",
            category="cognitive",
            score=score,
            completed_at=datetime(2026, 10, 1, tzinfo=timezone.utc),
        )
    ]


def _scoring_kwargs(outcomes=None):
    candidate = SimpleNamespace(
        id=uuid4(), full_name="Pat", corporate_id=uuid4(), package_id=uuid4()
    )
    package = SimpleNamespace(description="Ops lead role", title="Ops", target_role="Ops")
    return {
        "candidate": candidate,
        "package": package,
        "assessments": [],
        "progresses": [],
        "responses": [],
        "outcomes": outcomes if outcomes is not None else _outcomes(),
    }


def _provider_503(_prompt: str) -> str:
    raise RuntimeError("503 UNAVAILABLE. model is experiencing high demand")


@pytest.mark.asyncio
async def test_get_or_evaluate_persists_failed_status_on_provider_error(monkeypatch):
    session = _patch_write_session(monkeypatch, FakeSession())
    evaluation, status = await JdScoringService.get_or_evaluate(
        session, complete=_provider_503, **_scoring_kwargs()
    )
    assert evaluation is None
    assert status == "failed"
    # Claim + failed-row persist + refund: no completion ever came back, so
    # the claimed slot is returned (two UPDATEs: claim, then refund).
    assert session.commits == 3
    assert session.synthesis_claims == 2
    row = session.added[0]
    assert row.status == EVAL_STATUS_FAILED
    assert "503 UNAVAILABLE" in row.last_error
    assert row.payload == {}
    assert row.overall_fit is None
    assert not evaluation_is_ok(row)


@pytest.mark.asyncio
async def test_terminal_synthesis_error_logs_exception_and_records_last_error(
    monkeypatch, caplog
):
    kwargs = _scoring_kwargs()
    session = _patch_write_session(monkeypatch, FakeSession())

    def complete(_prompt: str) -> str:
        raise RuntimeError("synthesis exploded")

    with caplog.at_level(logging.ERROR, logger="app.services.jd_scoring"):
        evaluation, status = await JdScoringService.get_or_evaluate(
            session, complete=complete, **kwargs
        )

    assert evaluation is None
    assert status == "failed"
    assert session.added[0].last_error == "synthesis exploded"
    records = [r for r in caplog.records if r.message == "report_synthesis_failed"]
    assert records
    assert records[-1].candidate_id == str(kwargs["candidate"].id)
    assert records[-1].exc_info is not None


def _stub_gemini_client(monkeypatch, generate_content):
    """Point synthesis at a fake SDK client and skip real backoff sleeps."""
    client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    monkeypatch.setattr(gemini_client, "get_client", lambda: client)
    monkeypatch.setattr(gemini_client.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(gemini_client.settings, "GEMINI_FALLBACK_MODELS", "")
    monkeypatch.setattr(gemini_client.settings, "GEMINI_MODEL", "gemini-3.5-flash")
    monkeypatch.setattr(gemini_client.settings, "GEMINI_MAX_RETRIES", 3)
    monkeypatch.setattr(gemini_client.settings, "GEMINI_BACKGROUND_MAX_RETRIES", 5)


def _transient_gemini_errors():
    from google.genai.errors import ClientError, ServerError

    return [
        ServerError(503, {"error": {"status": "UNAVAILABLE", "message": "busy"}}),
        ClientError(429, {"error": {"status": "RESOURCE_EXHAUSTED", "message": "quota"}}),
        httpx.ReadTimeout("The read operation timed out"),
    ]


@pytest.mark.parametrize("error_index", [0, 1, 2])
def test_complete_with_gemini_retries_transient_errors_then_succeeds(
    monkeypatch, error_index
):
    calls = {"n": 0}
    seen: dict = {}

    def generate_content(*, model, contents, config):
        calls["n"] += 1
        seen["config"] = config
        if calls["n"] < SYNTHESIS_MAX_ATTEMPTS:
            raise _transient_gemini_errors()[error_index]
        return SimpleNamespace(text='{"ok": true}', model_version=model)

    _stub_gemini_client(monkeypatch, generate_content)
    with gemini_client.background_retry_profile():
        result = complete_with_gemini("prompt")

    assert calls["n"] == SYNTHESIS_MAX_ATTEMPTS
    assert result == '{"ok": true}'
    assert seen["config"].thinking_config.thinking_budget == SYNTHESIS_THINKING_BUDGET
    assert seen["config"].http_options.timeout == SYNTHESIS_TIMEOUT_MS


def test_complete_with_gemini_stops_after_three_persistent_503s(monkeypatch):
    from google.genai.errors import ServerError

    calls = {"n": 0}

    def generate_content(*, model, contents, config):
        calls["n"] += 1
        raise ServerError(503, {"error": {"status": "UNAVAILABLE", "message": "busy"}})

    _stub_gemini_client(monkeypatch, generate_content)
    with gemini_client.background_retry_profile():
        with pytest.raises(ServerError):
            complete_with_gemini("prompt")
    assert calls["n"] == SYNTHESIS_MAX_ATTEMPTS


def test_complete_with_gemini_does_not_retry_terminal_client_errors(monkeypatch):
    from google.genai.errors import ClientError

    calls = {"n": 0}

    def generate_content(*, model, contents, config):
        calls["n"] += 1
        raise ClientError(400, {"error": {"status": "INVALID_ARGUMENT", "message": "bad"}})

    _stub_gemini_client(monkeypatch, generate_content)
    with gemini_client.background_retry_profile():
        with pytest.raises(ClientError):
            complete_with_gemini("prompt")
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_get_or_evaluate_persists_failed_status_on_malformed_json(monkeypatch):
    session = _patch_write_session(monkeypatch, FakeSession())
    _evaluation, status = await JdScoringService.get_or_evaluate(
        session, complete=lambda _p: "not-json", **_scoring_kwargs()
    )
    assert status == "failed"
    assert session.added[0].status == EVAL_STATUS_FAILED
    assert "invalid_synthesis_json" in session.added[0].last_error


@pytest.mark.asyncio
async def test_get_or_evaluate_failure_clears_stale_payload_for_changed_jd(monkeypatch):
    stale = SimpleNamespace(
        jd_hash="old-jd", status=EVAL_STATUS_OK, payload=VALID_SYNTHESIS, overall_fit=72,
        last_error=None, model="m", generated_at=None,
    )
    session = _patch_write_session(monkeypatch, FakeSession(existing=stale))
    _evaluation, status = await JdScoringService.get_or_evaluate(
        session, complete=_provider_503, **_scoring_kwargs()
    )
    assert status == "failed"
    assert stale.status == EVAL_STATUS_FAILED
    assert stale.payload == {}
    assert stale.overall_fit is None


@pytest.mark.asyncio
async def test_get_or_evaluate_retries_failed_row_and_records_served_model(monkeypatch):
    kwargs = _scoring_kwargs()
    failed = SimpleNamespace(
        jd_hash=synthesis_cache_key(kwargs["package"].description, kwargs["outcomes"]),
        status=EVAL_STATUS_FAILED, payload={}, overall_fit=None,
        last_error="503", model="gemini-3.6-flash", generated_at=None,
    )
    session = _patch_write_session(monkeypatch, FakeSession(existing=failed))
    calls = {"n": 0}

    usage = {
        "prompt_tokens": 900,
        "candidates_tokens": 400,
        "thoughts_tokens": None,
        "total_tokens": 1300,
        "estimated_cost_usd": 0.00495,
        "model": "gemini-3.5-flash",
    }

    def complete(_prompt: str) -> str:
        calls["n"] += 1
        return ModelText.tagged(json.dumps(VALID_SYNTHESIS_ASSESSED), "gemini-3.5-flash", usage)

    evaluation, status = await JdScoringService.get_or_evaluate(
        session, complete=complete, **kwargs
    )
    assert calls["n"] == 1
    assert status == "generated"
    assert evaluation.executive_summary.startswith("Solid quantitative")
    assert failed.status == EVAL_STATUS_OK
    assert failed.last_error is None
    assert failed.overall_fit is None
    assert failed.model == "gemini-3.5-flash"
    assert failed.usage == usage
    assert "overall_fit" not in failed.payload
    assert evaluation_is_ok(failed)


@pytest.mark.asyncio
async def test_get_or_evaluate_releases_db_before_gemini_and_writes_on_fresh_session(
    monkeypatch,
):
    """Gemini must not run while a DB transaction is still open on the read session."""
    read_session = FakeSession()
    write_session = FakeSession()
    events: list[str] = []

    async def tracked_rollback():
        events.append("rollback")
        read_session.rollbacks += 1

    read_session.rollback = tracked_rollback  # type: ignore[method-assign]

    class _WriteCM:
        async def __aenter__(self):
            events.append("write_enter")
            return write_session

        async def __aexit__(self, *_exc):
            events.append("write_exit")
            return False

    monkeypatch.setattr("app.services.jd_scoring.SessionLocal", lambda: _WriteCM())

    def complete(_prompt: str) -> str:
        events.append("gemini")
        assert "rollback" in events
        assert "write_enter" not in events
        return json.dumps(VALID_SYNTHESIS_ASSESSED)

    evaluation, status = await JdScoringService.get_or_evaluate(
        read_session, complete=complete, **_scoring_kwargs()
    )
    assert status == "generated"
    assert evaluation is not None
    # Claim commits on the read session before release; Gemini must still
    # run only after rollback, and the narrative write uses a fresh session.
    assert events == ["rollback", "gemini", "write_enter", "write_exit"]
    assert read_session.commits == 1
    assert read_session.synthesis_claims == 1
    assert write_session.commits == 1
    assert write_session.added[0].status == EVAL_STATUS_OK


@pytest.mark.asyncio
async def test_get_or_evaluate_no_missing_greenlet_after_release(monkeypatch):
    """Regression: rollback before Gemini must not MissingGreenlet on persist.

    ``_release_read_transaction`` rolls back the read session, which expires
    ORM attributes. Persisting must use primitive UUIDs captured beforehand —
    not ``candidate.corporate_id`` / ``package_id`` (lazy reload → MissingGreenlet).
    """

    class _Base(DeclarativeBase):
        pass

    class _Cand(_Base):
        __tablename__ = "jd_scoring_expire_probe"
        id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
        corporate_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
        package_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
        full_name: Mapped[str] = mapped_column(String(255), nullable=False)

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    # expire_on_commit=True mirrors the dangerous default; rollback still expires
    # even when False, but this makes the post-release probe unambiguous.
    read_maker = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=True
    )
    async with engine.begin() as conn:
        await conn.run_sync(_Base.metadata.create_all)

    cand_id, corp_id, pkg_id = uuid4(), uuid4(), uuid4()
    write_session = FakeSession()
    monkeypatch.setattr("app.services.jd_scoring.SessionLocal", lambda: write_session)

    async with read_maker() as session:
        session.add(
            _Cand(
                id=cand_id,
                corporate_id=corp_id,
                package_id=pkg_id,
                full_name="Pat",
            )
        )
        await session.commit()
        candidate = await session.get(_Cand, cand_id)
        assert candidate is not None

        # Cache lookup hits CandidateEvaluation; stub empty so we regenerate.
        # UPDATE statements are the synthesis-attempt claim (RETURNING count).
        async def _empty_eval(stmt):
            if getattr(stmt, "is_update", False):
                return _ClaimResult()
            return _Result(None)

        session.execute = _empty_eval  # type: ignore[method-assign]

        evaluation, status = await JdScoringService.get_or_evaluate(
            session,
            candidate=candidate,  # type: ignore[arg-type]
            package=SimpleNamespace(
                description="Ops lead role", title="Ops", target_role="Ops"
            ),
            assessments=[],
            progresses=[],
            responses=[],
            outcomes=_outcomes(),
            complete=lambda _p: json.dumps(VALID_SYNTHESIS),
        )

        assert status == "generated"
        assert evaluation is not None
        assert write_session.commits == 1
        row = write_session.added[0]
        assert row.candidate_id == cand_id
        assert row.corporate_id == corp_id
        assert row.package_id == pkg_id
        assert row.status == EVAL_STATUS_OK

        # Release expired the ORM instance; do not touch attrs (lazy reload would
        # raise MissingGreenlet / StatementError outside an await greenlet).
        # Persistence above must have used the pre-release UUID snapshots.
        insp = sa_inspect(candidate)
        assert "corporate_id" in insp.unloaded or insp.expired

    await engine.dispose()


@pytest.mark.asyncio
async def test_get_or_evaluate_cache_hit_skips_provider():
    kwargs = _scoring_kwargs()
    ok_row = SimpleNamespace(
        jd_hash=synthesis_cache_key(kwargs["package"].description, kwargs["outcomes"]),
        status=EVAL_STATUS_OK, payload=VALID_SYNTHESIS,
    )

    def complete(_prompt: str) -> str:
        raise AssertionError("cache hit must not call Gemini")

    evaluation, status = await JdScoringService.get_or_evaluate(
        FakeSession(existing=ok_row), complete=complete, **kwargs
    )
    assert status == "cached"
    assert evaluation.strengths == VALID_SYNTHESIS["strengths"]


@pytest.mark.asyncio
async def test_score_change_invalidates_cached_synthesis(monkeypatch):
    kwargs = _scoring_kwargs(outcomes=_outcomes(score=40.0))
    ok_row = SimpleNamespace(
        jd_hash=synthesis_cache_key(kwargs["package"].description, _outcomes(score=80.0)),
        status=EVAL_STATUS_OK, payload=VALID_SYNTHESIS, overall_fit=None,
        last_error=None, model="m", generated_at=None,
    )
    session = _patch_write_session(monkeypatch, FakeSession(existing=ok_row))
    calls = {"n": 0}

    def complete(_prompt: str) -> str:
        calls["n"] += 1
        return json.dumps(VALID_SYNTHESIS_ASSESSED)

    _evaluation, status = await JdScoringService.get_or_evaluate(
        session, complete=complete, **kwargs
    )
    assert status == "generated"
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_legacy_jd_fit_row_is_regenerated_not_served(monkeypatch):
    kwargs = _scoring_kwargs()
    legacy = SimpleNamespace(
        jd_hash=synthesis_cache_key(kwargs["package"].description, kwargs["outcomes"]),
        status=EVAL_STATUS_OK, payload=LEGACY_FIT, overall_fit=72,
        last_error=None, model="m", generated_at=None,
    )
    session = _patch_write_session(monkeypatch, FakeSession(existing=legacy))
    evaluation, status = await JdScoringService.get_or_evaluate(
        session,
        complete=lambda _p: json.dumps(VALID_SYNTHESIS),
        **kwargs,
    )
    assert status == "generated"
    assert legacy.overall_fit is None
    assert "hiring_recommendation" not in legacy.payload
    assert evaluation.areas_to_explore[0] == (
        "May take longer to commit when information is incomplete."
    )


def test_cache_key_changes_with_prompt_inputs():
    base = synthesis_cache_key("Role", _outcomes(80.0))
    assert base == synthesis_cache_key("Role", _outcomes(80.0))
    assert base != synthesis_cache_key("Other role", _outcomes(80.0))
    assert base != synthesis_cache_key("Role", _outcomes(81.0))


@pytest.mark.asyncio
async def test_failure_record_error_does_not_raise_into_report_path(monkeypatch):
    session = _patch_write_session(monkeypatch, FakeSession(fail_commit=True))
    evaluation, status = await JdScoringService.get_or_evaluate(
        session, complete=_provider_503, **_scoring_kwargs()
    )
    assert (evaluation, status) == (None, "failed")
    # release-read rollback + commit-failure rollback on the write session
    assert session.rollbacks >= 1


def test_evaluation_is_ok_treats_legacy_rows_without_status_as_ok():
    assert evaluation_is_ok(SimpleNamespace(payload=VALID_SYNTHESIS))
    assert not evaluation_is_ok(None)
    assert not evaluation_is_ok(SimpleNamespace(status=EVAL_STATUS_OK, payload={}))


def test_report_html_follows_design_guide_layout():
    html = ReportService.render_report_html(
        {
            "candidate_id": "00000000-0000-0000-0000-000000000001",
            "candidate_full_name": "Jane Doe",
            "candidate_email": "jane@example.com",
            "target_role": "Analyst",
            "company_name": "Acme",
            "synthesis_status": "ok",
            "total_assessments_completed": 1,
            "headline": "Results align with the analytical priority.",
            "key_takeaways": ["Takeaway one.", "Takeaway two.", "Takeaway three."],
            "executive_summary": "Summary text.",
            "role_alignment": [
                {"capability_key": "cap_analytical",
                 "capability_label": "Analytical thinking and problem solving",
                 "importance": "critical", "alignment": "results_partly_align",
                 "alignment_label": "Results partly align", "confidence": "moderate",
                 "evidence": "Mid-scale reasoning results."},
            ],
            "strengths": ["Clear reasoning."],
            "areas_to_explore": ["May prefer clear guidance when priorities shift."],
            "interview_focus_areas": ["Handling shifting priorities"],
            "verify_separately": ["SQL proficiency"],
            "competency_breakdown": [
                {"category": "Cognitive", "assessment_name": "CogniCheck", "score": 81.3,
                 "display_score": "81.3", "band": "High", "performance_summary": "Strong."},
            ],
            "custom_questions": [],
        }
    )
    order = [
        "Results align with the analytical priority.",
        "Takeaway two.",
        "Executive summary",
        "Role alignment",
        "mq-align-results_partly_align",
        "They are not scores, and they are not a pass or fail.",
        "Results by assessment",
        "Areas to explore",
        "Interview focus areas",
        "Verify separately",
        "Responsible use",
    ]
    body = html[html.index("<body>"):]
    positions = [body.index(marker) for marker in order]
    assert positions == sorted(positions)
    # Bars show band text, never the percentage.
    assert ">81.3%<" not in html and "81.3% ·" not in html and ">High<" in html
    # Footer is a running element declared before the body content; no pass/fail colours.
    assert html.index('class="mq-footer"') < html.index('class="mindq-report"')
    for colour in ("#86efac", "#f0fdf4", "#fdba74", "#92400e"):
        assert colour not in html
    assert "#5B33C9" in html and "#FFF1F3" in html
    assert not re.search(r"\bAI\b", html)
