"""Tests for GET /api/v1/candidates/{id}/report-data."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import candidate_reports
from app.api.v1.candidate_reports import router
from app.auth import HRUserContext, get_current_hr_user
from app.database import get_db
from app.schemas.jd_evaluation import ReportNarrative
from app.services import background
from app.services.jd_scoring import MAX_CANDIDATE_SYNTHESIS_ATTEMPTS, CachedSynthesis

DONE = datetime(2026, 10, 1, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def corp_id():
    return uuid4()


@pytest.fixture
def candidate_id():
    return uuid4()


@pytest.fixture
def app(corp_id):
    application = FastAPI()
    application.include_router(router, prefix="/api/v1/candidates")

    async def _hr():
        return HRUserContext(
            user_id=uuid4(),
            corporate_id=corp_id,
            email="hr@test.com",
            role="hr",
        )

    async def _db():
        yield MagicMock()

    application.dependency_overrides[get_current_hr_user] = _hr
    application.dependency_overrides[get_db] = _db
    return application


@pytest.fixture
def synthesis_stub(monkeypatch):
    """Stub the cache read and catalog; fail loudly if the route touches Gemini."""
    state: dict = {
        "result": CachedSynthesis(None, "skipped", needs_refresh=False),
        "calls": [],
        "refreshed": [],
        "missing_evals": False,
    }

    async def _read_cached(_db, **kwargs):
        state["calls"].append(kwargs)
        return state["result"]

    async def _forbidden(*_a, **_k):
        raise AssertionError("report view must not call Gemini inline")

    async def _refresh(candidate_id):
        state["refreshed"].append(candidate_id)

    async def _catalog(_db, _assessments):
        return state.get("catalog", {})

    monkeypatch.setattr(
        candidate_reports.JdScoringService, "read_cached", staticmethod(_read_cached)
    )
    monkeypatch.setattr(
        candidate_reports.JdScoringService, "get_or_evaluate", staticmethod(_forbidden)
    )
    monkeypatch.setattr(
        candidate_reports.TechnicalEvalService, "evaluate_candidate", staticmethod(_forbidden)
    )
    monkeypatch.setattr(candidate_reports, "enqueue_refresh_report_synthesis", _refresh)
    monkeypatch.setattr(candidate_reports, "load_catalog_categories", _catalog)
    monkeypatch.setattr(
        candidate_reports.TechnicalEvalService,
        "has_missing_open_evals",
        staticmethod(lambda *_a, **_k: state["missing_evals"]),
    )
    # Snapshot lookup is a separate execute; keep unit fixtures on the live path.
    async def _no_snapshot(_db, _candidate_id):
        return None

    monkeypatch.setattr(candidate_reports, "read_report_snapshot", _no_snapshot)
    monkeypatch.setattr(background, "_ai_jobs_inflight", {})
    monkeypatch.setattr(background, "_last_view_refresh", {})
    return state


def _scalar_result(value):
    result = MagicMock()
    result.scalar_one_or_none.return_value = value
    return result


def _context_result(candidate, package, corporate, snapshot=None):
    """The report-data route's single candidate + package + corporate + snapshot row."""
    result = MagicMock()
    result.one_or_none.return_value = (
        None if candidate is None else (candidate, package, corporate, snapshot)
    )
    return result


def _scalars_result(values):
    result = MagicMock()
    result.scalars.return_value.all.return_value = values
    return result


def _client(app, results):
    db = MagicMock()
    db.execute = AsyncMock(side_effect=results)

    async def _db():
        yield db

    app.dependency_overrides[get_db] = _db
    return TestClient(app)


def _candidate(candidate_id, corp_id, package_id):
    return SimpleNamespace(
        id=candidate_id,
        corporate_id=corp_id,
        package_id=package_id,
        full_name="Pat Lee",
        email="pat@ex.com",
    )


def test_report_data_forbids_other_tenant(app, corp_id, candidate_id):
    candidate = _candidate(candidate_id, uuid4(), uuid4())
    client = _client(app, [_context_result(candidate, None, None)])
    res = client.get(f"/api/v1/candidates/{candidate_id}/report-data")
    assert res.status_code == 403


def _full_fixture(candidate_id, corp_id):
    package_id = uuid4()
    big_five_gm = uuid4()
    tech_id = uuid4()
    custom_id = uuid4()
    big_five_id = uuid4()
    pending_id = uuid4()
    candidate = _candidate(candidate_id, corp_id, package_id)
    package = SimpleNamespace(id=package_id, target_role="Data Analyst", title="Analyst pack")
    corporate = SimpleNamespace(
        id=corp_id, name="Acme", logo_url="https://cdn.example.com/acme-logo.png"
    )
    assessments = [
        SimpleNamespace(
            id=big_five_id,
            title="Big Five",
            module_kind="psychometric",
            global_module_id=big_five_gm,
            questions=[{"id": "p1", "text": "I stay calm", "type": "likert", "trait": "N"}],
            position=0,
        ),
        SimpleNamespace(
            id=tech_id, title="SQL Basics", module_kind="technical",
            global_module_id=uuid4(), questions=[], position=1,
        ),
        SimpleNamespace(
            id=custom_id,
            title="Custom Technical",
            module_kind="technical",
            global_module_id=None,
            questions=[
                {
                    "id": "c1",
                    "prompt": "Explain indexes",
                    "type": "open_ended",
                    "correct_answer_or_rubric": "secret",
                    "evaluated_competency": "SQL",
                },
                {"id": "c2", "prompt": "Which isolation level?", "type": "mcq", "correct_answer": "A"},
            ],
            position=2,
        ),
        SimpleNamespace(
            id=pending_id, title="Wrap-up Tech", module_kind="technical",
            global_module_id=None, questions=[], position=3,
        ),
    ]
    progress = [
        SimpleNamespace(
            assessment_id=big_five_id, score=None, status="COMPLETED", completed_at=DONE,
            facet_scores={"N": {"mean": 4.0, "n": 2}},
        ),
        SimpleNamespace(
            assessment_id=tech_id, score=80, status="COMPLETED", completed_at=DONE, facet_scores=None
        ),
        SimpleNamespace(
            assessment_id=custom_id, score=90, status="COMPLETED", completed_at=DONE, facet_scores=None
        ),
        SimpleNamespace(
            assessment_id=pending_id, score=55, status="COMPLETED", completed_at=DONE, facet_scores=None
        ),
    ]
    responses = [
        SimpleNamespace(
            assessment_id=custom_id,
            question_id="c1",
            response={
                "answer": "B-trees",
                "ai_score": 86,
                "ai_evaluation": "Clear explanation of B-tree indexes.",
                "ai_eval_status": "ok",
                "scorecard": ["Correctness: strong"],
            },
        ),
        SimpleNamespace(assessment_id=custom_id, question_id="c2", response={"answer": "A"}),
    ]
    results = [
        _context_result(candidate, package, corporate),
        _scalars_result(assessments),
        _scalars_result(progress),
        _scalars_result(responses),
    ]
    return results, big_five_gm


SYNTHESIS = ReportNarrative.model_validate(
    {
        "headline": "Results align with analytical priorities for the analyst role.",
        "key_takeaways": [
            "Strong SQL and temperament signals for the role.",
            "May prefer clearer guidance on isolation trade-offs.",
            "Treat self-report results as supporting evidence.",
        ],
        "executive_summary": "Strong SQL fundamentals with calm temperament.",
        "role_alignment": [],
        "strengths": [
            "Solid indexing rationale.",
            "Applies calm judgment under pressure.",
            "Shows structured analytical reasoning.",
        ],
        "areas_to_explore": [
            "May prefer clearer guidance on isolation trade-offs.",
            "May take longer to commit when information is incomplete.",
            "May benefit from confirming composure under change.",
        ],
        "work_environment_notes": [
            "May settle well with clear analytical ownership.",
            "May prefer steady collaboration over constant switching.",
        ],
        "interview_focus_areas": [
            "SQL trade-off reasoning.",
            "Handling ambiguous requirements.",
            "Working pace under change.",
        ],
        "verify_separately": [],
        "support_suggestions": [],
        "reliability_notes": [],
        "competency_breakdown": [
            {
                "assessment_key": "A1",
                "assessment_name": "Big Five",
                "performance_summary": "Calm and steady.",
                "role_relevance": "Supports composure for the analyst role.",
            },
            {
                "assessment_key": "A2",
                "assessment_name": "SQL Basics",
                "performance_summary": "Strong SQL. Hire now.",
                "role_relevance": "Supports the technical SQL requirement.",
            },
        ],
        "category_summaries": [
            {"category": "Personality", "summary": "Calm and steady under pressure."},
        ],
    }
)


def test_report_data_returns_mindq_report_shape(app, corp_id, candidate_id, synthesis_stub):
    results, big_five_gm = _full_fixture(candidate_id, corp_id)
    synthesis_stub["catalog"] = {big_five_gm: "personality"}
    synthesis_stub["result"] = CachedSynthesis(SYNTHESIS, "ok", needs_refresh=False)
    res = _client(app, results).get(f"/api/v1/candidates/{candidate_id}/report-data")
    assert res.status_code == 200
    body = res.json()

    assert body["candidate_full_name"] == "Pat Lee"
    assert body["candidate_email"] == "pat@ex.com"
    assert body["target_role"] == "Data Analyst"
    assert body["total_assessments_completed"] == 4
    assert body["category_averages"] is None
    assert body["executive_summary"] == "Strong SQL fundamentals with calm temperament."
    assert body["strengths"][0] == "Solid indexing rationale."
    assert body["areas_to_explore"][0] == (
        "May prefer clearer guidance on isolation trade-offs."
    )
    assert body["headline"].startswith("Results align")
    assert len(body["key_takeaways"]) == 3
    assert "risks_and_antipatterns" not in body
    assert body["synthesis_status"] == "ok"
    assert body["company_logo_url"] == "https://cdn.example.com/acme-logo.png"

    breakdown = body["competency_breakdown"]
    assert [(b["category"], b["assessment_name"], b["score"]) for b in breakdown] == [
        ("Personality", "Big Five", None),
        ("Technical", "SQL Basics", 80.0),
        ("Technical", "Custom Technical", 90.0),
        ("Technical", "Wrap-up Tech", 55.0),
    ]
    assert breakdown[0]["score_kind"] == "traits"
    assert breakdown[0]["subscales"][0]["name"] == "Neuroticism"
    assert breakdown[0]["subscales"][0]["position_pct"] == 75.0
    assert breakdown[1]["performance_summary"] == "Strong SQL."
    assert breakdown[2]["performance_summary"].startswith("Pat scored 90% on Custom Technical")
    assert body["category_summaries"] == [
        {"category": "Personality", "summary": "Calm and steady under pressure."}
    ]

    for forbidden in ("overall_fit", "recommendation_key", "recommendation_label", "jd_fit"):
        assert forbidden not in body

    assert len(body["custom_questions"]) == 2
    cq = next(q for q in body["custom_questions"] if q["id"] == "c1")
    assert cq["ai_evaluation"] == "Clear explanation of B-tree indexes."
    assert cq["score"] == 86.0
    assert cq["scorecard"] == ["Correctness: strong"]
    assert "correct_answer" not in str(body)
    assert "secret" not in str(body)
    assert "I stay calm" not in str(body)

    passed = synthesis_stub["calls"][0]["outcomes"]
    assert [o.key for o in passed] == ["A1", "A2", "A3", "A4"]
    assert synthesis_stub["refreshed"] == []


def test_report_data_requeues_when_synthesis_failed(app, corp_id, candidate_id, synthesis_stub):
    """Opening a failed report enqueues synthesis instead of staying failed."""
    results, _gm = _full_fixture(candidate_id, corp_id)
    synthesis_stub["result"] = CachedSynthesis(None, "failed", needs_refresh=False)
    res = _client(app, results).get(f"/api/v1/candidates/{candidate_id}/report-data")
    assert res.status_code == 200
    body = res.json()
    assert body["synthesis_status"] == "generating"
    assert synthesis_stub["refreshed"] == [candidate_id]
    assert body["executive_summary"] == ""
    assert body["strengths"] == []
    assert body["areas_to_explore"] == []
    assert body["headline"] == ""
    assert len(body["competency_breakdown"]) == 4
    assert all(b["performance_summary"] for b in body["competency_breakdown"])
    # Pillar summaries fall back to server-computed prose when synthesis fails.
    assert [s["category"] for s in body["category_summaries"]] == ["Personality"]
    assert "Big Five" in body["category_summaries"][0]["summary"]
    assert "averaged 75" not in body["category_summaries"][0]["summary"]


def test_report_data_skipped_synthesis_status(app, corp_id, candidate_id, synthesis_stub):
    results, _gm = _full_fixture(candidate_id, corp_id)
    synthesis_stub["result"] = CachedSynthesis(None, "skipped", needs_refresh=False)
    body = _client(app, results).get(f"/api/v1/candidates/{candidate_id}/report-data").json()
    assert body["synthesis_status"] == "skipped"


@pytest.mark.parametrize("state", ["missing", "stale"])
def test_report_data_queues_refresh_instead_of_awaiting_gemini(
    app, corp_id, candidate_id, synthesis_stub, state
):
    results, _gm = _full_fixture(candidate_id, corp_id)
    synthesis_stub["result"] = CachedSynthesis(None, state, needs_refresh=True)
    res = _client(app, results).get(f"/api/v1/candidates/{candidate_id}/report-data")
    assert res.status_code == 200
    body = res.json()
    assert body["synthesis_status"] == "generating"
    assert body["executive_summary"] == ""
    # Scores render immediately while the narrative is generated.
    assert [b["score"] for b in body["competency_breakdown"]][1:] == [80.0, 90.0, 55.0]
    assert synthesis_stub["refreshed"] == [candidate_id]


def test_report_data_does_not_requeue_while_job_inflight(
    app, corp_id, candidate_id, synthesis_stub
):
    results, _gm = _full_fixture(candidate_id, corp_id)
    synthesis_stub["result"] = CachedSynthesis(None, "missing", needs_refresh=True)
    background._ai_jobs_inflight[candidate_id] = 1
    body = _client(app, results).get(f"/api/v1/candidates/{candidate_id}/report-data").json()
    assert body["synthesis_status"] == "generating"
    assert synthesis_stub["refreshed"] == []


def test_report_data_polling_inside_lock_window_keeps_generating_without_requeue(
    app, corp_id, candidate_id, synthesis_stub
):
    """Polls never surface a terminal failure; the in-flight lock dedupes re-queues."""
    synthesis_stub["result"] = CachedSynthesis(None, "stale", needs_refresh=True)
    first, _gm = _full_fixture(candidate_id, corp_id)
    second, _gm = _full_fixture(candidate_id, corp_id)
    first_body = _client(app, first).get(f"/api/v1/candidates/{candidate_id}/report-data").json()
    second_body = _client(app, second).get(f"/api/v1/candidates/{candidate_id}/report-data").json()
    assert first_body["synthesis_status"] == "generating"
    assert second_body["synthesis_status"] == "generating"
    assert synthesis_stub["refreshed"] == [candidate_id]


@pytest.mark.asyncio
async def test_resolve_failed_synthesis_clears_stale_flag_and_requeues(monkeypatch):
    """A failed row from an earlier run self-heals on open instead of sticking."""
    queued: list = []

    async def _enqueue(cid):
        queued.append(cid)

    monkeypatch.setattr(candidate_reports, "enqueue_refresh_report_synthesis", _enqueue)
    cid = uuid4()
    status = await candidate_reports._resolve_synthesis_status(
        cid,
        CachedSynthesis(None, "failed", needs_refresh=True),
        missing_open_evals=False,
        queue_refresh=True,
        synthesis_attempts=1,
    )
    assert status == "generating"
    assert queued == [cid]


@pytest.mark.asyncio
async def test_resolve_reports_failed_only_once_auto_retries_are_spent(monkeypatch):
    enqueue = AsyncMock()
    monkeypatch.setattr(candidate_reports, "enqueue_refresh_report_synthesis", enqueue)
    status = await candidate_reports._resolve_synthesis_status(
        uuid4(),
        CachedSynthesis(None, "failed", needs_refresh=True),
        missing_open_evals=False,
        queue_refresh=True,
        synthesis_attempts=MAX_CANDIDATE_SYNTHESIS_ATTEMPTS,
    )
    assert status == "failed"
    enqueue.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["missing", "stale"])
async def test_resolve_synthesis_status_pending_when_warmer_skips_queue(state):
    """PDF warmers must not stamp missing/stale as failed (blocks reopen retry)."""
    status = await candidate_reports._resolve_synthesis_status(
        uuid4(),
        CachedSynthesis(None, state, needs_refresh=True),
        missing_open_evals=False,
        queue_refresh=False,
    )
    assert status == "pending"


def test_report_data_queues_technical_backfill_without_hiding_cached_narrative(
    app, corp_id, candidate_id, synthesis_stub
):
    results, _gm = _full_fixture(candidate_id, corp_id)
    synthesis_stub["result"] = CachedSynthesis(SYNTHESIS, "ok", needs_refresh=False)
    synthesis_stub["missing_evals"] = True
    body = _client(app, results).get(f"/api/v1/candidates/{candidate_id}/report-data").json()
    assert body["synthesis_status"] == "ok"
    assert body["executive_summary"] == "Strong SQL fundamentals with calm temperament."
    assert synthesis_stub["refreshed"] == [candidate_id]


def test_report_data_filters_localhost_logo(app, corp_id, candidate_id, synthesis_stub):
    package_id = uuid4()
    custom_id = uuid4()
    candidate = _candidate(candidate_id, corp_id, package_id)
    package = SimpleNamespace(id=package_id, target_role=None, title="Analyst pack")
    corporate = SimpleNamespace(
        id=corp_id,
        name="Acme",
        logo_url="http://127.0.0.1:54321/storage/v1/object/public/logos/x.png",
    )
    assessments = [
        SimpleNamespace(
            id=custom_id, title="Custom Technical", module_kind="technical",
            global_module_id=None, questions=[{"id": "c1", "prompt": "Q", "type": "open_ended"}],
            position=0,
        )
    ]
    progress = [
        SimpleNamespace(
            assessment_id=custom_id, score=50, status="COMPLETED", completed_at=None, facet_scores=None
        )
    ]
    responses = [
        SimpleNamespace(
            assessment_id=custom_id,
            question_id="c1",
            response={"answer": "x", "ai_score": 50, "ai_evaluation": "ok", "ai_eval_status": "ok"},
        )
    ]
    client = _client(
        app,
        [
            _context_result(candidate, package, corporate),
            _scalars_result(assessments),
            _scalars_result(progress),
            _scalars_result(responses),
        ],
    )
    body = client.get(f"/api/v1/candidates/{candidate_id}/report-data").json()
    assert body["company_logo_url"] is None
    assert body["target_role"] == "Analyst pack"


def test_report_data_with_no_completed_assessments(app, corp_id, candidate_id, synthesis_stub):
    package_id = uuid4()
    candidate = _candidate(candidate_id, corp_id, package_id)
    package = SimpleNamespace(id=package_id, target_role="Analyst", title="Pack")
    corporate = SimpleNamespace(id=corp_id, name="Acme", logo_url=None)
    client = _client(
        app,
        [
            _context_result(candidate, package, corporate),
            _scalars_result([]),
            _scalars_result([]),
            _scalars_result([]),
        ],
    )
    body = client.get(f"/api/v1/candidates/{candidate_id}/report-data").json()
    assert body["total_assessments_completed"] == 0
    assert body["category_averages"] is None
    assert body["competency_breakdown"] == []
    assert body["completed_at"] is None


def test_report_data_includes_failed_ai_eval_keys(app, corp_id, candidate_id, synthesis_stub):
    """Failed Gemini grading must still surface non-null ai_evaluation + status."""
    package_id = uuid4()
    custom_id = uuid4()
    candidate = _candidate(candidate_id, corp_id, package_id)
    package = SimpleNamespace(id=package_id, target_role="Analyst", title="Pack")
    corporate = SimpleNamespace(id=corp_id, name="Acme", logo_url=None)
    assessments = [
        SimpleNamespace(
            id=custom_id,
            title="Custom Technical",
            module_kind="technical",
            global_module_id=None,
            questions=[
                {"id": "c1", "prompt": "Explain indexes", "type": "open_ended", "evaluated_competency": "SQL"}
            ],
            position=0,
        ),
    ]
    progress = [
        SimpleNamespace(
            assessment_id=custom_id, score=None, status="COMPLETED", completed_at=None, facet_scores=None
        )
    ]
    responses = [
        SimpleNamespace(
            assessment_id=custom_id,
            question_id="c1",
            response={
                "answer": "B-trees",
                "ai_score": None,
                "ai_evaluation": (
                    "Evaluation pending or unavailable due to temporary upstream provider latency."
                ),
                "ai_eval_status": "failed",
                "ai_eval_error": "503",
            },
        )
    ]
    client = _client(
        app,
        [
            _context_result(candidate, package, corporate),
            _scalars_result(assessments),
            _scalars_result(progress),
            _scalars_result(responses),
        ],
    )
    res = client.get(f"/api/v1/candidates/{candidate_id}/report-data")
    assert res.status_code == 200
    body = res.json()
    cq = body["custom_questions"][0]
    assert "latency" in cq["ai_evaluation"]
    assert cq["score"] is None
    assert cq["ai_eval_status"] == "failed"
    # Unscored modules stay out of the breakdown and out of the header count.
    assert body["total_assessments_completed"] == 0
    assert body["competency_breakdown"] == []
    assert body["category_averages"] is None


def _partial_fixture(candidate_id, corp_id, *, close_time):
    """3 technical modules: one done, one timed out (overtime), one never started."""
    package_id = uuid4()
    candidate = _candidate(candidate_id, corp_id, package_id)
    package = SimpleNamespace(
        id=package_id, target_role="Analyst", title="Pack", close_time=close_time
    )
    corporate = SimpleNamespace(id=corp_id, name="Acme", logo_url=None)
    done_id, timed_id, never_id = uuid4(), uuid4(), uuid4()
    assessments = [
        SimpleNamespace(
            id=aid, title=title, module_kind="technical", global_module_id=None,
            questions=[], position=pos,
        )
        for pos, (aid, title) in enumerate(
            [(done_id, "SQL"), (timed_id, "Python"), (never_id, "Go")]
        )
    ]
    progress = [
        SimpleNamespace(
            assessment_id=done_id, score=80, status="COMPLETED", completed_at=DONE,
            facet_scores=None, overtime=False,
        ),
        SimpleNamespace(
            assessment_id=timed_id, score=40, status="COMPLETED", completed_at=DONE,
            facet_scores=None, overtime=True,
        ),
    ]
    return [
        _context_result(candidate, package, corporate),
        _scalars_result(assessments),
        _scalars_result(progress),
        _scalars_result([]),
    ]


def test_report_data_incomplete_after_deadline_releases_finished_modules(
    app, corp_id, candidate_id, synthesis_stub
):
    """Deadline passed, 2/3 finalized: report released with Not started row + synthesis."""
    synthesis_stub["result"] = CachedSynthesis(None, "missing", needs_refresh=True)
    client = _client(
        app,
        _partial_fixture(
            candidate_id, corp_id, close_time=datetime.now(timezone.utc) - timedelta(hours=1)
        ),
    )
    body = client.get(f"/api/v1/candidates/{candidate_id}/report-data").json()

    assert body["incomplete"] is True
    assert body["total_assessments"] == 3
    assert body["total_assessments_completed"] == 2
    rows = {r["assessment_name"]: r for r in body["competency_breakdown"]}
    assert rows["SQL"]["score"] == 80 and rows["SQL"]["scores_released"] is True
    assert rows["Python"]["timed_out"] is True and rows["Python"]["scores_released"] is True
    assert rows["Go"]["score"] is None
    assert rows["Go"]["status"] == "NOT_STARTED"
    assert rows["Go"]["status_note"] == "Not started"
    # Synthesis is requested for the incomplete candidate (partial data).
    assert synthesis_stub["calls"], "synthesis cache should be consulted"
    assert body["synthesis_status"] == "generating"
    assert synthesis_stub["refreshed"] == [candidate_id]


def test_report_data_partial_before_deadline_stays_masked(
    app, corp_id, candidate_id, synthesis_stub
):
    client = _client(
        app,
        _partial_fixture(
            candidate_id, corp_id, close_time=datetime.now(timezone.utc) + timedelta(days=1)
        ),
    )
    body = client.get(f"/api/v1/candidates/{candidate_id}/report-data").json()

    assert body["incomplete"] is False
    assert body["synthesis_status"] == "pending"
    assert all(r["score"] is None for r in body["competency_breakdown"])
    assert synthesis_stub["calls"] == []


@pytest.fixture
def snapshot_writes(monkeypatch):
    """Record view-path snapshot writes instead of executing them."""
    writes: list[dict] = []

    async def _upsert(_db, candidate, report, **kwargs):
        writes.append({"candidate": candidate, "report": report, **kwargs})

    monkeypatch.setattr(candidate_reports, "upsert_report_snapshot", _upsert)
    return writes


def _client_with_commit(app, results):
    db = MagicMock()
    db.execute = AsyncMock(side_effect=results)
    db.commit = AsyncMock()

    async def _db():
        yield db

    app.dependency_overrides[get_db] = _db
    return TestClient(app), db


def test_report_data_persists_final_live_report_as_snapshot(
    app, corp_id, candidate_id, synthesis_stub, snapshot_writes
):
    """A final live-assembled report is cached so the next view skips reassembly."""
    results, _gm = _full_fixture(candidate_id, corp_id)
    synthesis_stub["result"] = CachedSynthesis(SYNTHESIS, "ok", needs_refresh=False)
    client, db = _client_with_commit(app, results)
    before = datetime.now(timezone.utc)

    res = client.get(f"/api/v1/candidates/{candidate_id}/report-data")

    assert res.status_code == 200
    assert len(snapshot_writes) == 1
    write = snapshot_writes[0]
    assert write["report"].synthesis_status == "ok"
    assert write["commit"] is False
    assert write["only_if_older_than"] >= before
    db.begin_nested.assert_called_once()
    db.commit.assert_awaited_once()


def test_report_data_does_not_snapshot_while_open_evals_missing(
    app, corp_id, candidate_id, synthesis_stub, snapshot_writes
):
    """Pending open-ended grades keep the live path so later views re-queue them."""
    results, _gm = _full_fixture(candidate_id, corp_id)
    synthesis_stub["result"] = CachedSynthesis(SYNTHESIS, "ok", needs_refresh=False)
    synthesis_stub["missing_evals"] = True
    client, _db = _client_with_commit(app, results)

    assert client.get(f"/api/v1/candidates/{candidate_id}/report-data").status_code == 200
    assert snapshot_writes == []


def test_report_data_does_not_snapshot_generating_report(
    app, corp_id, candidate_id, synthesis_stub, snapshot_writes
):
    results, _gm = _full_fixture(candidate_id, corp_id)
    synthesis_stub["result"] = CachedSynthesis(None, "failed", needs_refresh=False)
    client, _db = _client_with_commit(app, results)

    body = client.get(f"/api/v1/candidates/{candidate_id}/report-data").json()
    assert body["synthesis_status"] == "generating"
    assert snapshot_writes == []


def test_report_data_survives_snapshot_write_failure(
    app, corp_id, candidate_id, synthesis_stub, monkeypatch
):
    """A failed best-effort snapshot write never fails the view."""

    async def _boom(*_a, **_k):
        raise RuntimeError("db down")

    monkeypatch.setattr(candidate_reports, "upsert_report_snapshot", _boom)
    results, _gm = _full_fixture(candidate_id, corp_id)
    synthesis_stub["result"] = CachedSynthesis(SYNTHESIS, "ok", needs_refresh=False)
    client, db = _client_with_commit(app, results)

    res = client.get(f"/api/v1/candidates/{candidate_id}/report-data")
    assert res.status_code == 200
    assert res.json()["synthesis_status"] == "ok"
    db.commit.assert_not_awaited()


def test_report_data_serves_stored_snapshot_in_one_round_trip(
    app, corp_id, candidate_id, synthesis_stub
):
    """The snapshot row rides along with the candidate: no second query."""
    from app.schemas.mindq_report import REPORT_SNAPSHOT_SCHEMA, MindQReportResponse

    package_id = uuid4()
    stored = MindQReportResponse(
        candidate_id=candidate_id,
        company_name="Acme",
        candidate_full_name="Pat Lee",
        candidate_email="pat@ex.com",
        target_role="Analyst",
        total_assessments_completed=1,
        executive_summary="Stored summary.",
        synthesis_status="ok",
        snapshot_schema=REPORT_SNAPSHOT_SCHEMA,
    )
    snapshot = SimpleNamespace(
        payload=stored.model_dump(mode="json"), synthesis_status="ok"
    )
    candidate = _candidate(candidate_id, corp_id, package_id)
    client, db = _client_with_commit(
        app, [_context_result(candidate, None, None, snapshot)]
    )

    res = client.get(f"/api/v1/candidates/{candidate_id}/report-data")

    assert res.status_code == 200
    assert res.json()["executive_summary"] == "Stored summary."
    assert db.execute.await_count == 1
    assert synthesis_stub["calls"] == []
    sql = str(db.execute.await_args.args[0])
    assert "candidate_reports" in sql and "corporates" in sql and "packages" in sql


def test_report_data_unknown_candidate_returns_404(app, candidate_id):
    client = _client(app, [_context_result(None, None, None)])
    assert client.get(f"/api/v1/candidates/{candidate_id}/report-data").status_code == 404


@pytest.mark.asyncio
async def test_assemble_without_context_loads_package_and_corporate_together(
    corp_id, candidate_id, synthesis_stub, snapshot_writes
):
    """Other callers (client portal, prewarm) get package + corporate in one query."""
    results, _gm = _full_fixture(candidate_id, corp_id)
    _context, *rest = results
    candidate, package, corporate, _snapshot = _context.one_or_none.return_value
    pair = MagicMock()
    pair.one_or_none.return_value = (package, corporate)
    db = MagicMock()
    db.execute = AsyncMock(side_effect=[pair, *rest])
    db.commit = AsyncMock()

    report = await candidate_reports.assemble_technical_report_data(db, candidate)

    assert report.company_name == "Acme"
    assert report.target_role == "Data Analyst"
    assert db.execute.await_count == 1 + len(rest)
    first_sql = str(db.execute.await_args_list[0].args[0])
    assert "packages" in first_sql and "corporates" in first_sql
