"""Unit tests for the MindQReport-parity WeasyPrint view model."""
from __future__ import annotations

from app.services.report_view import build_report_view, visible_subscales


def test_visible_subscales_hides_duplicate_single_metric():
    assert visible_subscales(
        "Personal Initiative",
        [{"name": "Personal Initiative", "position_pct": 70}],
    ) == []


def test_build_report_view_groups_and_bars():
    view = build_report_view(
        {
            "candidate_full_name": "Pat Doe",
            "candidate_email": "pat@example.com",
            "target_role": "Engineer",
            "company_name": "Acme",
            "synthesis_status": "ok",
            "total_assessments_completed": 2,
            "executive_summary": "Solid.",
            "strengths": ["Fast math."],
            "areas_to_explore": ["Pace."],
            "competency_breakdown": [
                {
                    "category": "Personality",
                    "assessment_name": "Work Style",
                    "score": 64,
                    "performance_summary": "Steady.",
                },
                {
                    "category": "Cognitive",
                    "assessment_name": "Math",
                    "score": 80,
                    "performance_summary": "Strong.",
                    "subscales": [
                        {"name": "Numeracy", "position_pct": 82, "band_label": "High"}
                    ],
                },
            ],
            "category_summaries": [
                {"category": "Cognitive", "summary": "Strong pillar."},
                {"category": "Technical", "summary": "Must not appear."},
            ],
            "custom_questions": [
                {
                    "id": "q1",
                    "prompt": "Explain retries",
                    "score": 90,
                    "ai_evaluation": "Good.",
                    "ai_eval_status": "ok",
                    "scorecard": ["Mentions backoff"],
                }
            ],
        }
    )

    assert view["total_completed"] == 2
    assert [g["category"] for g in view["groups"]] == ["Cognitive", "Personality"]
    assert view["groups"][0]["summary"] == "Strong pillar."
    cognitive_row = view["groups"][0]["rows"][0]
    assert cognitive_row["bar_width"] == 80.0
    assert cognitive_row["value_label"] == "80%"
    assert cognitive_row["subscales"][0]["value_label"] == "82% · High"
    # Prose summary is suppressed when facet bars are present.
    assert cognitive_row["summary"] == ""
    assert view["groups"][1]["rows"][0]["summary"] == "Steady."
    assert view["customs"][0]["score_label"] == "90%"
    assert view["customs"][0]["show_fallback"] is False


def test_build_report_view_maps_likert_mean_to_subscale_bars():
    view = build_report_view(
        {
            "candidate_full_name": "Pat Doe",
            "candidate_email": "pat@example.com",
            "target_role": "Engineer",
            "company_name": "Happy Mind",
            "synthesis_status": "ok",
            "total_assessments_completed": 1,
            "executive_summary": "Solid.",
            "strengths": [],
            "areas_to_explore": [],
            "competency_breakdown": [
                {
                    "category": "Personality",
                    "assessment_name": "Mini-IPIP",
                    "score": 70,
                    "performance_summary": "Pat completed Mini-IPIP (Extraversion Average).",
                    "subscales": [
                        {"name": "Extraversion", "mean": 3.0, "band_label": "Average"},
                        {"name": "Agreeableness", "mean": 5.0, "band_label": "High"},
                    ],
                }
            ],
            "category_summaries": [],
            "custom_questions": [],
        }
    )
    facets = view["groups"][0]["rows"][0]["subscales"]
    assert facets[0]["bar_width"] == 50.0
    assert facets[0]["value_label"] == "50% · Average"
    assert facets[1]["bar_width"] == 100.0
    assert view["groups"][0]["rows"][0]["summary"] == ""


def test_build_report_view_incomplete_lists_not_started_without_bar():
    view = build_report_view(
        {
            "candidate_full_name": "Pat Doe",
            "synthesis_status": "ok",
            "total_assessments_completed": 1,
            "total_assessments": 2,
            "incomplete": True,
            "competency_breakdown": [
                {
                    "category": "Cognitive",
                    "assessment_name": "Math",
                    "score": 80,
                    "performance_summary": "Strong.",
                },
                {
                    "category": "Cognitive",
                    "assessment_name": "Logic",
                    "score": None,
                    "status": "NOT_STARTED",
                    "scores_released": False,
                    "status_note": "Not started",
                },
            ],
        }
    )
    assert view["total_completed"] == 1
    assert view["total_assessments"] == 2 and view["incomplete"] is True
    assert "completion_label" not in view
    rows = view["groups"][0]["rows"]
    logic = next(r for r in rows if r["assessment_name"] == "Logic")
    assert logic["not_started"] is True
    assert logic["score"] is None and logic["bar_width"] == 0.0
    math = next(r for r in rows if r["assessment_name"] == "Math")
    assert math["not_started"] is False and math["bar_width"] == 80.0


def _six_of_seven_rows(*, released: bool) -> list[dict]:
    """6 / 7: five on time, Personal Initiative "Time up", one never started."""
    rows = [
        {
            "category": "Technical",
            "assessment_name": f"Module {i}",
            "score": 70.0 if released else None,
            "status": "COMPLETED",
            "scores_released": released,
        }
        for i in range(1, 6)
    ]
    rows.append(
        {
            "category": "Behavioral",
            "assessment_name": "Personal Initiative Scale",
            "score": 40.0 if released else None,
            "status": "TIMED_OUT",
            "timed_out": True,
            "scores_released": released,
        }
    )
    rows.append(
        {
            "category": "Behavioral",
            "assessment_name": "Values",
            "score": None,
            # Before the deadline an unstarted module is still PENDING.
            "status": "NOT_STARTED" if released else "PENDING",
            "scores_released": False,
        }
    )
    return rows


def test_build_report_view_withheld_six_of_seven_shows_ratio_and_status_rows():
    """Pre-deadline 6 / 7: never "1" (the lone time-up card) and no fake bar."""
    view = build_report_view(
        {
            "candidate_full_name": "Kai Evans",
            "synthesis_status": "pending",
            "total_assessments_completed": 6,
            "total_assessments": 7,
            "incomplete": False,
            "scores_withheld": True,
            "competency_breakdown": _six_of_seven_rows(released=False),
        }
    )
    assert (view["total_completed"], view["total_assessments"]) == (6, 7)
    assert view["show_completion_ratio"] is True
    assert view["scores_withheld"] is True
    rows = [r for g in view["groups"] for r in g["rows"]]
    assert len(rows) == 7 and all(r["withheld"] for r in rows)
    pis = next(r for r in rows if r["assessment_name"] == "Personal Initiative Scale")
    assert pis["status_label"] == "Time up"
    assert pis["score"] is None and pis["timed_out"] is False
    values = next(r for r in rows if r["assessment_name"] == "Values")
    assert values["status_label"] == "Not started"


def test_build_report_view_withheld_derived_from_rows_without_flag():
    """Payloads from before ``scores_withheld`` existed are still recognised."""
    view = build_report_view(
        {
            "candidate_full_name": "Kai Evans",
            "total_assessments_completed": 6,
            "total_assessments": 7,
            "competency_breakdown": _six_of_seven_rows(released=False),
        }
    )
    assert view["scores_withheld"] is True
    assert view["total_completed"] == 6 and view["show_completion_ratio"] is True


def test_build_report_view_incomplete_six_of_seven_after_deadline():
    view = build_report_view(
        {
            "candidate_full_name": "Kai Evans",
            "synthesis_status": "ok",
            "executive_summary": "Summary.",
            "total_assessments_completed": 6,
            "total_assessments": 7,
            "incomplete": True,
            "competency_breakdown": _six_of_seven_rows(released=True),
        }
    )
    assert (view["total_completed"], view["total_assessments"]) == (6, 7)
    assert view["show_completion_ratio"] is True
    assert view["scores_withheld"] is False
    rows = [r for g in view["groups"] for r in g["rows"]]
    pis = next(r for r in rows if r["assessment_name"] == "Personal Initiative Scale")
    assert pis["timed_out"] is True and pis["score"] == 40.0
    values = next(r for r in rows if r["assessment_name"] == "Values")
    assert values["not_started"] is True and values["bar_width"] == 0.0


def test_build_report_view_complete_candidate_has_no_ratio():
    view = build_report_view(
        {
            "candidate_full_name": "Pat Doe",
            "total_assessments_completed": 2,
            "total_assessments": 2,
            "competency_breakdown": [
                {"category": "Technical", "assessment_name": "SQL", "score": 80},
                {"category": "Technical", "assessment_name": "Go", "score": 60},
            ],
        }
    )
    assert view["total_completed"] == 2
    assert view["show_completion_ratio"] is False and view["scores_withheld"] is False
