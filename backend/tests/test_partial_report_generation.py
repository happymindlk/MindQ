"""Incomplete-after-deadline reports: breakdown, pillar summaries and synthesis.

Scenario under test: the package ``close_time`` has passed and the candidate
finished 6 / 7 modules: four on time, one "Time up" (finalized by the expiry
sweep at exactly ``expires_at``, so ``overtime`` stays False) and one never
started.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.schemas.jd_evaluation import ReportNarrative
from app.schemas.mindq_report import REPORT_SNAPSHOT_SCHEMA, MindQReportResponse
from app.services import assessment_expiry
from app.services.jd_scoring import (
    CachedSynthesis,
    JdScoringService,
    build_evidence,
    validate_narrative_keys,
)
from app.services.report_snapshot import read_report_snapshot, snapshot_is_stale
from app.services.report_synthesis import (
    build_category_summaries,
    build_competency_breakdown,
    build_module_outcomes,
    performance_summaries,
    prompt_assessments,
)
from tests.test_candidate_report_data import (  # noqa: F401  (pytest fixtures)
    _candidate,
    _client,
    _context_result,
    _scalars_result,
    app,
    candidate_id,
    corp_id,
    synthesis_stub,
)
from tests.test_jd_scoring import VALID_SYNTHESIS, FakeSession, _patch_write_session

START = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)
UNSTARTED_QUESTION = "Which value matters most to you at work?"

# (title, module_kind, catalog category, score, kind of attempt)
MODULES = [
    ("Logic", "psychometric", "cognitive", 72.0, "done"),
    ("Big Five", "psychometric", "personality", 65.0, "done"),
    ("Work Style", "psychometric", "behavioral", 58.0, "done"),
    ("SQL", "technical", None, 80.0, "done"),
    ("Python", "technical", None, 40.0, "time_up"),
    ("Excel", "technical", None, 70.0, "done"),
    ("Values", "psychometric", "behavioral", None, "not_started"),
]


def _suite(*, time_up_score: float | None = 40.0):
    """Assessments, progress rows and catalog for the 6 / 7 scenario."""
    assessments, progress, catalog = [], [], {}
    for pos, (title, kind, category, score, attempt) in enumerate(MODULES):
        gid = uuid4() if category else None
        if gid:
            catalog[gid] = category
        questions = (
            [{"id": "q1", "text": UNSTARTED_QUESTION, "type": "mcq", "options": ["a", "b"]}]
            if attempt == "not_started"
            else []
        )
        assessment = SimpleNamespace(
            id=uuid4(),
            title=title,
            module_kind=kind,
            global_module_id=gid,
            questions=questions,
            position=pos,
        )
        assessments.append(assessment)
        if attempt == "not_started":
            continue
        expires = START + timedelta(minutes=30)
        progress.append(
            SimpleNamespace(
                assessment_id=assessment.id,
                status="COMPLETED",
                score=time_up_score if attempt == "time_up" else score,
                started_at=START,
                expires_at=expires,
                # The expiry sweep stamps completed_at = expires_at and the
                # server duration equals the limit, so overtime stays False.
                completed_at=expires if attempt == "time_up" else START + timedelta(minutes=20),
                overtime=False,
                facet_scores=None,
                score_details=None,
                derived_profile=None,
            )
        )
    return assessments, progress, catalog


def _narrative(keys: list[str], *, extra_keys: tuple[str, ...] = ()) -> ReportNarrative:
    return ReportNarrative.model_validate(_narrative_payload(keys, extra_keys=extra_keys))


def _narrative_payload(keys: list[str], *, extra_keys: tuple[str, ...] = ()) -> dict:
    return {
        **VALID_SYNTHESIS,
        "competency_breakdown": [
            {
                "assessment_key": key,
                "assessment_name": key,
                "performance_summary": f"Gemini summary for {key}.",
                "role_relevance": f"Relevant to the analyst role for {key}.",
            }
            for key in (*keys, *extra_keys)
        ],
        "category_summaries": [
            {"category": label, "summary": f"Gemini {label} pillar summary."}
            for label in ("Cognitive", "Personality", "Behavioral")
        ],
    }


# --- outcomes, breakdown and pillar summaries ---------------------------------


def test_six_of_seven_closed_releases_finished_modules_and_lists_not_started():
    assessments, progress, catalog = _suite()
    outcomes = build_module_outcomes(assessments, progress, [], catalog, package_closed=True)

    released = [o for o in outcomes if o.scores_released]
    assert len(released) == 6
    by_title = {o.title: o for o in outcomes}
    assert by_title["Python"].timed_out, "sweep-finalized module must render as Time up"
    assert by_title["Python"].score == 40.0
    assert by_title["Values"].status == "NOT_STARTED"
    assert by_title["Values"].scores_released is False

    # Gemini is only asked about the six finished modules.
    prompt = prompt_assessments(outcomes)
    assert [row["assessment_name"] for row in prompt] == [
        "Logic", "Big Five", "Work Style", "SQL", "Python", "Excel",
    ]

    synthesis = _narrative([row["assessment_key"] for row in prompt])
    summaries = performance_summaries("Pat Lee", outcomes, synthesis)
    rows = build_competency_breakdown(outcomes, summaries, synthesis)
    assert len(rows) == 7
    finished = [r for r in rows if r.scores_released]
    assert len(finished) == 6
    assert all(r.performance_summary and r.performance_summary.startswith("Gemini") for r in finished)
    assert all(r.role_relevance for r in finished)
    python = next(r for r in rows if r.assessment_name == "Python")
    assert python.timed_out and python.status == "TIMED_OUT" and python.score == 40.0
    values = next(r for r in rows if r.assessment_name == "Values")
    assert values.score is None and values.status_note == "Not started"

    pillars = build_category_summaries("Pat Lee", outcomes, synthesis)
    assert [(p.category, p.summary) for p in pillars] == [
        ("Cognitive", "Gemini Cognitive pillar summary."),
        ("Personality", "Gemini Personality pillar summary."),
        ("Behavioral", "Gemini Behavioral pillar summary."),
    ]


def test_unscored_time_up_module_keeps_its_row():
    """A time-up module scored as nothing still renders (0 / Incomplete), never drops."""
    assessments, progress, catalog = _suite(time_up_score=None)
    outcomes = build_module_outcomes(assessments, progress, [], catalog, package_closed=True)
    rows = build_competency_breakdown(outcomes, performance_summaries("Pat Lee", outcomes, None))
    python = next(r for r in rows if r.assessment_name == "Python")
    assert python.scores_released and python.timed_out
    assert python.display_score == "Incomplete"
    assert sum(1 for r in rows if r.scores_released) == 6
    # Fallback prose keeps every finished module and pillar populated pre-synthesis.
    assert all(r.performance_summary for r in rows if r.scores_released)
    assert len(build_category_summaries("Pat Lee", outcomes, None)) == 3


def test_zero_of_seven_closed_releases_nothing():
    assessments, _progress, catalog = _suite()
    outcomes = build_module_outcomes(assessments, [], [], catalog, package_closed=True)
    assert not any(o.scores_released for o in outcomes)
    assert prompt_assessments(outcomes) == []
    assert build_category_summaries("Pat Lee", outcomes, None) == []


# --- Gemini synthesis on partial data -----------------------------------------


def test_evidence_lists_not_started_module_without_its_question_bank():
    assessments, progress, catalog = _suite()
    outcomes = build_module_outcomes(assessments, progress, [], catalog, package_closed=True)
    evidence = build_evidence(
        assessments, progress, [], withheld=[o.id for o in outcomes if not o.scores_released]
    )
    values = next(e for e in evidence if e["title"] == "Values")
    assert values["status"] == "NOT_STARTED"
    assert "mcq" not in values and UNSTARTED_QUESTION not in json.dumps(evidence)
    assert len(evidence) == 7


def test_stray_not_started_key_is_dropped_instead_of_failing_synthesis():
    narrative = _narrative(["A1", "A2"], extra_keys=("A7",))
    validate_narrative_keys(narrative, [{"assessment_key": "A1"}, {"assessment_key": "A2"}])
    assert [i.assessment_key for i in narrative.competency_breakdown] == ["A1", "A2"]


@pytest.mark.asyncio
async def test_get_or_evaluate_generates_synthesis_for_six_of_seven(monkeypatch):
    assessments, progress, catalog = _suite()
    outcomes = build_module_outcomes(assessments, progress, [], catalog, package_closed=True)
    released_keys = [row["assessment_key"] for row in prompt_assessments(outcomes)]
    not_started_key = next(o.key for o in outcomes if not o.scores_released)
    prompts: list[str] = []

    def complete(prompt: str) -> str:
        prompts.append(prompt)
        # Gemini also "summarises" the Not started module under its key.
        return json.dumps(_narrative_payload(released_keys, extra_keys=(not_started_key,)))

    session = _patch_write_session(monkeypatch, FakeSession())
    candidate = SimpleNamespace(
        id=uuid4(), full_name="Pat Lee", corporate_id=uuid4(), package_id=uuid4()
    )
    package = SimpleNamespace(description="Analyst role", title="Pack", target_role="Analyst")

    narrative, status = await JdScoringService.get_or_evaluate(
        session,
        candidate=candidate,
        package=package,
        assessments=assessments,
        progresses=progress,
        responses=[],
        outcomes=outcomes,
        complete=complete,
    )

    assert status == "generated"
    assert len(prompts) == 1, "stray key must not force a retry"
    assert UNSTARTED_QUESTION not in prompts[0]
    assert sorted(i.assessment_key for i in narrative.competency_breakdown) == sorted(released_keys)
    assert narrative.executive_summary and narrative.summaries_by_category()
    assert session.added and session.added[0].status == "ok"


# --- report-data endpoint (on-demand open) -------------------------------------


def _report_results(candidate_id, corp_id, *, close_time):
    assessments, progress, catalog = _suite()
    package_id = uuid4()
    candidate = _candidate(candidate_id, corp_id, package_id)
    package = SimpleNamespace(
        id=package_id, target_role="Analyst", title="Pack", close_time=close_time,
        description="Analyst role",
    )
    corporate = SimpleNamespace(id=corp_id, name="Acme", logo_url=None)
    results = [
        _context_result(candidate, package, corporate),
        _scalars_result(assessments),
        _scalars_result(progress),
        _scalars_result([]),
    ]
    return results, catalog


def test_report_data_six_of_seven_after_deadline_is_fully_populated(
    app, corp_id, candidate_id, synthesis_stub
):
    results, catalog = _report_results(
        candidate_id, corp_id, close_time=datetime.now(timezone.utc) - timedelta(minutes=5)
    )
    synthesis_stub["catalog"] = catalog
    synthesis_stub["result"] = CachedSynthesis(
        _narrative(["A1", "A2", "A3", "A4", "A5", "A6"]), "ok", needs_refresh=False
    )

    body = _client(app, results).get(f"/api/v1/candidates/{candidate_id}/report-data").json()

    assert body["incomplete"] is True
    assert body["scores_withheld"] is False
    assert body["synthesis_status"] == "ok"
    assert (body["total_assessments_completed"], body["total_assessments"]) == (6, 7)
    assert body["executive_summary"] and body["strengths"] and body["key_takeaways"]
    rows = body["competency_breakdown"]
    assert len(rows) == 7
    finished = [r for r in rows if r["scores_released"]]
    assert len(finished) == 6
    assert all(r["performance_summary"].startswith("Gemini") for r in finished)
    python = next(r for r in rows if r["assessment_name"] == "Python")
    assert python["timed_out"] is True and python["score"] == 40.0
    values = next(r for r in rows if r["assessment_name"] == "Values")
    assert values["status"] == "NOT_STARTED" and values["score"] is None
    assert [c["category"] for c in body["category_summaries"]] == [
        "Cognitive", "Personality", "Behavioral",
    ]
    assert all(c["summary"].startswith("Gemini") for c in body["category_summaries"])
    # The cached synthesis was looked up against the six released modules only.
    outcomes = synthesis_stub["calls"][0]["outcomes"]
    assert len(prompt_assessments(outcomes)) == 6


def test_report_data_missing_synthesis_after_deadline_queues_generation(
    app, corp_id, candidate_id, synthesis_stub
):
    results, catalog = _report_results(
        candidate_id, corp_id, close_time=datetime.now(timezone.utc) - timedelta(minutes=5)
    )
    synthesis_stub["catalog"] = catalog
    synthesis_stub["result"] = CachedSynthesis(None, "missing", needs_refresh=True)

    body = _client(app, results).get(f"/api/v1/candidates/{candidate_id}/report-data").json()

    assert body["synthesis_status"] == "generating"
    assert synthesis_stub["refreshed"] == [candidate_id]
    # Breakdown and pillar summaries are already populated from fallbacks.
    assert sum(1 for r in body["competency_breakdown"] if r["scores_released"]) == 6
    assert len(body["category_summaries"]) == 3


def test_report_data_six_of_seven_before_deadline_stays_masked(
    app, corp_id, candidate_id, synthesis_stub
):
    results, catalog = _report_results(
        candidate_id, corp_id, close_time=datetime.now(timezone.utc) + timedelta(days=1)
    )
    synthesis_stub["catalog"] = catalog

    body = _client(app, results).get(f"/api/v1/candidates/{candidate_id}/report-data").json()

    assert body["incomplete"] is False
    assert body["scores_withheld"] is True
    # The header counts finalized modules (time-up included), not rendered cards.
    assert (body["total_assessments_completed"], body["total_assessments"]) == (6, 7)
    assert body["synthesis_status"] == "pending"
    assert len(body["competency_breakdown"]) == 7
    assert not any(r["scores_released"] for r in body["competency_breakdown"])
    assert all(r["score"] is None for r in body["competency_breakdown"])
    assert body["category_summaries"] == []
    assert synthesis_stub["calls"] == [] and synthesis_stub["refreshed"] == []


# --- stale snapshots -------------------------------------------------------------


def _snapshot_payload(**overrides) -> dict:
    row = {
        "category": "Technical",
        "assessment_name": "SQL",
        "score": None,
        "scores_released": False,
        "status": "COMPLETED",
    }
    payload = {
        "candidate_id": str(uuid4()),
        "company_name": "Acme",
        "synthesis_status": "skipped",
        "candidate_full_name": "Pat Lee",
        "candidate_email": "pat@ex.com",
        "target_role": "Analyst",
        "executive_summary": "",
        "total_assessments_completed": 0,
        "total_assessments": 2,
        "competency_breakdown": [row],
        "snapshot_schema": REPORT_SNAPSHOT_SCHEMA,
    }
    payload.update(overrides)
    return payload


def test_snapshot_staleness_rules():
    released = {"category": "Technical", "assessment_name": "SQL", "score": 80.0}
    not_started = {
        "category": "Technical", "assessment_name": "Go", "score": None,
        "scores_released": False, "status": "NOT_STARTED",
    }
    masked = MindQReportResponse.model_validate(_snapshot_payload())
    empty = MindQReportResponse.model_validate(_snapshot_payload(competency_breakdown=[]))
    partial = MindQReportResponse.model_validate(
        _snapshot_payload(incomplete=True, competency_breakdown=[released, not_started])
    )
    complete = MindQReportResponse.model_validate(
        _snapshot_payload(competency_breakdown=[released])
    )
    assert snapshot_is_stale(masked)  # pre-deadline, scores withheld
    assert not snapshot_is_stale(empty)  # e.g. a complete package with nothing scored
    assert not snapshot_is_stale(partial)
    assert not snapshot_is_stale(complete)


@pytest.mark.asyncio
async def test_masked_snapshot_falls_through_to_live_assembly():
    row = SimpleNamespace(payload=_snapshot_payload(), synthesis_status="skipped")
    result = MagicMock()
    result.scalar_one_or_none.return_value = row
    session = AsyncMock()
    session.execute = AsyncMock(return_value=result)

    assert await read_report_snapshot(session, uuid4()) is None


# --- deadline sweep ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_sweep_does_not_double_queue_candidate_whose_timer_it_finalized(monkeypatch):
    """finalize -> score -> synthesis already covers them; no premature parallel run."""
    finalized_cand, partial_cand = uuid4(), uuid4()
    monkeypatch.setattr(
        assessment_expiry,
        "closed_package_candidates",
        AsyncMock(return_value=([finalized_cand], [finalized_cand, partial_cand])),
    )
    monkeypatch.setattr(
        assessment_expiry,
        "finalize_expired_assessment",
        AsyncMock(return_value=[(finalized_cand, uuid4())]),
    )
    enqueue = AsyncMock()
    monkeypatch.setattr(assessment_expiry, "enqueue_refresh_report_synthesis", enqueue)

    finalized, queued = await assessment_expiry.process_closed_package(AsyncMock(), uuid4())

    assert (finalized, queued) == (1, 1)
    enqueue.assert_awaited_once_with(partial_cand, await_inline=False)


def test_report_view_and_synthesis_job_share_one_cache_key():
    """report-data copies progress rows; the copy must yield the same outcomes.

    A different key would mark the stored synthesis "stale" on every open
    while the job keeps reporting "cached": narrative never shown.
    """
    from app.api.v1.candidate_reports import _progress_with_facet_scores
    from app.services.jd_scoring import synthesis_cache_key

    assessments, progress, catalog = _suite()
    raw = build_module_outcomes(assessments, progress, [], catalog, package_closed=True)
    viewed = build_module_outcomes(
        assessments,
        _progress_with_facet_scores(assessments, progress),
        [],
        catalog,
        package_closed=True,
    )
    assert synthesis_cache_key("Analyst role", raw) == synthesis_cache_key("Analyst role", viewed)
    assert [o.timed_out for o in raw] == [o.timed_out for o in viewed]
