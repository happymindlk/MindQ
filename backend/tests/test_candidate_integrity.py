from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.exceptions import (
    AssessmentAlreadySubmittedError,
    AssessmentNotFoundError,
    AssessmentNotStartedError,
    AssessmentTimeExpiredError,
)
from app.schemas.candidate import CandidateQuestion, CandidateTestResponse, strip_answer_keys
from app.services.candidate_service import CandidateService, ensure_not_submitted
from app.api.v1.candidate import _raise_integrity
from app.auth import get_current_candidate
from app.database import get_db
from app.main import app


LEAKY_QUESTION = {
    "id": "q1",
    "text": "What is 2+2?",
    "type": "mcq",
    "options": ["3", "4"],
    "correct_answer": "4",
    "is_correct": True,
}


def test_candidate_question_drops_answer_keys():
    question = CandidateQuestion.model_validate(LEAKY_QUESTION)
    dumped = question.model_dump()
    assert "correct_answer" not in dumped
    assert "is_correct" not in dumped
    assert dumped["id"] == "q1"
    assert dumped["options"] == ["3", "4"]


def test_candidate_test_response_strips_nested_keys():
    payload = CandidateTestResponse.model_validate(
        {
            "id": uuid4(),
            "title": "Math",
            "description": None,
            "time_limit_minutes": 10,
            "questions": [LEAKY_QUESTION],
        }
    )
    dumped = payload.model_dump()
    assert "correct_answer" not in dumped["questions"][0]
    assert "is_correct" not in dumped["questions"][0]


def test_ensure_not_submitted_allows_in_progress():
    ensure_not_submitted(None)
    ensure_not_submitted(SimpleNamespace(status="IN_PROGRESS"))
    ensure_not_submitted(SimpleNamespace(status="NOT_STARTED"))


def test_ensure_not_submitted_locks_completed():
    with pytest.raises(AssessmentAlreadySubmittedError) as exc:
        ensure_not_submitted(SimpleNamespace(status="COMPLETED"))
    assert str(exc.value) == "Assessment already completed. Modifications are locked."


def test_strip_answer_keys_pops_without_mutating_source():
    source = [dict(LEAKY_QUESTION)]
    source[0]["benchmark_rubric"] = "secret rubric"
    source[0]["correct_answer_or_rubric"] = "also secret"
    source[0]["allow_multiple"] = True
    sanitized = strip_answer_keys(source)
    assert "correct_answer" not in sanitized[0]
    assert "benchmark_rubric" not in sanitized[0]
    assert "correct_answer_or_rubric" not in sanitized[0]
    assert sanitized[0].get("allow_multiple") is True
    assert source[0]["correct_answer"] == "4"
    assert source[0]["benchmark_rubric"] == "secret rubric"
    assert source[0]["correct_answer_or_rubric"] == "also secret"


def test_answers_from_responses_extracts_values():
    rows = [
        SimpleNamespace(question_id="q1", response={"answer": "4"}),
        SimpleNamespace(question_id="q2", response={"value": 3}),
        SimpleNamespace(question_id="q3", response={"answer": ""}),
    ]
    assert CandidateService.answers_from_responses(rows) == {"q1": "4", "q2": 3}


def test_raise_integrity_409_contract():
    with pytest.raises(HTTPException) as exc:
        _raise_integrity(AssessmentAlreadySubmittedError())
    assert exc.value.status_code == 409
    assert exc.value.detail == {
        "code": "ALREADY_SUBMITTED",
        "message": "Assessment already completed. Modifications are locked.",
    }


def test_raise_integrity_404_contract():
    with pytest.raises(HTTPException) as exc:
        _raise_integrity(AssessmentNotFoundError())
    assert exc.value.status_code == 404
    assert exc.value.detail == "Test not found"


def _async_session(*, assessment_title: str = "Math") -> AsyncMock:
    """Async DB session stub that supports session-log writes + title lookup."""
    session = AsyncMock()
    session.add = MagicMock()
    title_row = MagicMock()
    title_row.first.return_value = (assessment_title,)
    title_row.scalar_one_or_none.return_value = assessment_title
    session.execute = AsyncMock(return_value=title_row)
    session.commit = AsyncMock()
    session.refresh = AsyncMock()
    return session


@pytest.fixture
def candidate_client(async_client):
    fake_candidate = SimpleNamespace(
        id=uuid4(),
        corporate_id=uuid4(),
        package_id=uuid4(),
    )

    async def _candidate():
        return fake_candidate

    async def _db():
        yield _async_session()

    app.dependency_overrides[get_current_candidate] = _candidate
    app.dependency_overrides[get_db] = _db
    try:
        yield async_client, fake_candidate
    finally:
        app.dependency_overrides.clear()


def _assessment(assessment_id, questions=None):
    return SimpleNamespace(
        id=assessment_id,
        title="Math",
        description="desc",
        time_limit_minutes=15,
        questions=questions or [LEAKY_QUESTION],
    )


@pytest.mark.asyncio
async def test_get_test_response_omits_answer_keys(candidate_client, monkeypatch):
    client, _ = candidate_client
    assessment_id = uuid4()
    fake = _assessment(assessment_id)

    async def load_context(session, candidate, aid, *, for_update=False, include_answers=False):
        assert aid == assessment_id
        assert include_answers is True
        return fake, None, {"q1": "4"}

    monkeypatch.setattr(CandidateService, "load_runner_context", load_context)
    response = await client.get(f"/api/v1/candidate/test/{assessment_id}")
    assert response.status_code == 200
    body = response.json()
    question = body["questions"][0]
    assert question["text"] == "What is 2+2?"
    assert "correct_answer" not in question
    assert "is_correct" not in question
    assert body["answers"] == {"q1": "4"}
    # GET must not start the clock; started_at stays null until POST /start.
    assert body["started_at"] is None
    assert body["remaining_seconds"] == 15 * 60
    assert body["write_remaining_seconds"] == 15 * 60 + 15


@pytest.mark.asyncio
async def test_get_test_returns_server_remaining_seconds_for_started_attempt(
    candidate_client, monkeypatch
):
    client, _ = candidate_client
    assessment_id = uuid4()
    progress = SimpleNamespace(
        status="IN_PROGRESS",
        started_at=datetime.now(timezone.utc) - timedelta(seconds=120),
    )

    async def load_context(session, candidate, aid, *, for_update=False, include_answers=False):
        return _assessment(assessment_id), progress, {}

    monkeypatch.setattr(CandidateService, "load_runner_context", load_context)
    body = (await client.get(f"/api/v1/candidate/test/{assessment_id}")).json()
    assert body["started_at"].endswith("Z") or body["started_at"].endswith("+00:00")
    assert 15 * 60 - 122 <= body["remaining_seconds"] <= 15 * 60 - 120
    assert (
        15 * 60 + 15 - 122
        <= body["write_remaining_seconds"]
        <= 15 * 60 + 15 - 120
    )


@pytest.mark.asyncio
async def test_start_only_starts_the_requested_module(candidate_client, monkeypatch):
    client, _ = candidate_client
    target_id = uuid4()
    started_ids: list = []

    async def require_writable(
        session, candidate, aid, for_update=False, include_questions=True
    ):
        return _assessment(aid), None

    async def ensure_started(session, candidate, assessment, progress, **_kwargs):
        started_ids.append(assessment.id)
        return SimpleNamespace(status="IN_PROGRESS", started_at=datetime.now(timezone.utc))

    monkeypatch.setattr(CandidateService, "require_writable_assessment", require_writable)
    monkeypatch.setattr(CandidateService, "ensure_started", ensure_started)
    response = await client.post(f"/api/v1/candidate/test/{target_id}/start")
    assert response.status_code == 200
    body = response.json()
    assert started_ids == [target_id]
    assert body["status"] == "IN_PROGRESS"
    assert body["remaining_seconds"] in (15 * 60, 15 * 60 - 1)
    assert body["write_remaining_seconds"] in (15 * 60 + 15, 15 * 60 + 15 - 1)


@pytest.mark.asyncio
async def test_start_records_module_start_with_parsed_os_and_browser(
    async_client, monkeypatch
):
    """MODULE_START rows carry OS / browser parsed from the request headers."""
    candidate = SimpleNamespace(id=uuid4(), corporate_id=uuid4(), package_id=uuid4())
    db = _async_session()

    async def _candidate():
        return candidate

    async def _db():
        yield db

    async def require_writable(session, cand, aid, for_update=False, include_questions=True):
        return _assessment(aid), None

    async def ensure_started(session, cand, assessment, progress, **_kwargs):
        return SimpleNamespace(
            status="IN_PROGRESS",
            assessment_id=assessment.id,
            started_at=datetime.now(timezone.utc),
            expires_at=None,
        )

    monkeypatch.setattr(CandidateService, "require_writable_assessment", require_writable)
    monkeypatch.setattr(CandidateService, "ensure_started", ensure_started)
    app.dependency_overrides[get_current_candidate] = _candidate
    app.dependency_overrides[get_db] = _db
    android_edge = (
        "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Mobile Safari/537.36 EdgA/131.0.0.0"
    )
    try:
        response = await async_client.post(
            f"/api/v1/candidate/test/{uuid4()}/start",
            headers={"User-Agent": android_edge, "X-Device-Id": "device-a"},
        )
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200
    rows = [c.args[0] for c in db.add.call_args_list if getattr(c.args[0], "event_type", None) == "MODULE_START"]
    (row,) = rows
    assert row.device_type == "mobile"
    assert (row.os_name, row.os_version) == ("Android", "14")
    assert row.browser_name == "Edge Mobile"
    assert row.browser_version and row.browser_version.startswith("131")
    assert row.device_id == "device-a"


@pytest.mark.asyncio
async def test_get_test_carries_module_notices_at_test_level(candidate_client, monkeypatch):
    client, _ = candidate_client
    assessment_id = uuid4()
    fake = _assessment(assessment_id)
    fake.show_top_disclaimer = True
    fake.top_disclaimer_text = "Module top note."
    fake.show_confidentiality_notice = True
    fake.confidentiality_notice_text = "Module confidentiality note."

    async def load_context(session, candidate, aid, *, for_update=False, include_answers=False):
        return fake, None, {}

    monkeypatch.setattr(CandidateService, "load_runner_context", load_context)
    response = await client.get(f"/api/v1/candidate/test/{assessment_id}")
    assert response.status_code == 200
    body = response.json()
    assert body["show_top_disclaimer"] is True
    assert body["top_disclaimer_text"] == "Module top note."
    assert body["show_confidentiality_notice"] is True
    assert body["confidentiality_notice_text"] == "Module confidentiality note."
    # Notices are presentation-only test-level fields, not question payloads.
    assert "top_disclaimer_text" not in body["questions"][0]
    assert "confidentiality_notice_text" not in body["questions"][0]


SERVER_ONLY_QUESTIONS = [
    {
        "id": "sjt1",
        "text": "A teammate misses a deadline.",
        "type": "sjt",
        "options": ["Escalate", "Help", "Ignore", "Blame"],
        "option_weights": [1, 3, 0, 0],
        "sme_rationale": "Help is the keyed best response.",
        "facet": "Teamwork",
        "media_url": "https://example.supabase.co/storage/v1/object/public/assessment-media/a.png",
    },
    {
        "id": "mcq1",
        "text": "Pick primes",
        "type": "mcq",
        "options": ["2", "4", "5"],
        "allow_multiple": True,
        "correct_keys": [0, 2],
        "correct_answer": ["2", "5"],
    },
    {
        "id": "crt1",
        "text": "Bat and ball",
        "type": "crt",
        "accepted_answers": ["5", "0.05"],
        "match": "numeric",
    },
    {
        "id": "lik1",
        "text": "I enjoy parties",
        "type": "likert",
        "reverse_scored": True,
        "likert_label_1": "Never",
        "likert_label_5": "Always",
    },
]


@pytest.mark.asyncio
async def test_get_test_never_leaks_weights_rationale_or_keys(candidate_client, monkeypatch):
    client, _ = candidate_client
    assessment_id = uuid4()
    fake = SimpleNamespace(
        id=assessment_id,
        title="Mixed",
        description=None,
        time_limit_minutes=None,
        duration_seconds=180,
        timer_mode="strict",
        shuffle_questions=False,
        questions=SERVER_ONLY_QUESTIONS,
    )

    async def load_context(session, candidate, aid, *, for_update=False, include_answers=False):
        return fake, None, {}

    monkeypatch.setattr(CandidateService, "load_runner_context", load_context)
    response = await client.get(f"/api/v1/candidate/test/{assessment_id}")
    assert response.status_code == 200
    body = response.json()
    raw = response.text
    for secret in (
        "option_weights",
        "sme_rationale",
        "correct_keys",
        "correct_answer",
        "accepted_answers",
        "reverse_scored",
        "keyed best response",
        "0.05",
    ):
        assert secret not in raw, secret
    by_id = {q["id"]: q for q in body["questions"]}
    assert by_id["sjt1"]["media_url"].endswith("/assessment-media/a.png")
    assert by_id["lik1"]["likert_label_5"] == "Always"
    assert body["duration_seconds"] == 180
    assert body["timer_mode"] == "strict"
    assert body["write_remaining_seconds"] == 180 + 15


@pytest.mark.asyncio
async def test_get_test_409_when_already_submitted(candidate_client, monkeypatch):
    client, _ = candidate_client
    assessment_id = uuid4()

    async def load_context(session, candidate, aid, *, for_update=False, include_answers=False):
        raise AssessmentAlreadySubmittedError()

    monkeypatch.setattr(CandidateService, "load_runner_context", load_context)
    response = await client.get(f"/api/v1/candidate/test/{assessment_id}")
    assert response.status_code == 409
    assert response.json() == {
        "detail": {
            "code": "ALREADY_SUBMITTED",
            "message": "Assessment already completed. Modifications are locked.",
        }
    }


@pytest.mark.asyncio
async def test_autosave_409_when_already_submitted(candidate_client, monkeypatch):
    client, _ = candidate_client

    async def autosave(session, candidate, save_data):
        raise AssessmentAlreadySubmittedError()

    monkeypatch.setattr(CandidateService, "autosave_response", autosave)
    response = await client.post(
        "/api/v1/candidate/autosave",
        json={
            "assessment_id": str(uuid4()),
            "question_id": "q1",
            "response": {"answer": "4"},
        },
    )
    assert response.status_code == 409
    assert response.json() == {
        "detail": {
            "code": "ALREADY_SUBMITTED",
            "message": "Assessment already completed. Modifications are locked.",
        }
    }


@pytest.mark.asyncio
async def test_autosave_409_time_expired_is_structured(candidate_client, monkeypatch):
    client, _ = candidate_client

    async def autosave(session, candidate, save_data):
        raise AssessmentTimeExpiredError()

    monkeypatch.setattr(CandidateService, "autosave_response", autosave)
    response = await client.post(
        "/api/v1/candidate/autosave",
        json={"assessment_id": str(uuid4()), "question_id": "q1", "response": {"answer": "4"}},
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "TIME_EXPIRED"


@pytest.mark.asyncio
async def test_autosave_409_not_started_is_structured(candidate_client, monkeypatch):
    client, _ = candidate_client

    async def autosave(session, candidate, save_data):
        raise AssessmentNotStartedError()

    monkeypatch.setattr(CandidateService, "autosave_response", autosave)
    response = await client.post(
        "/api/v1/candidate/autosave",
        json={"assessment_id": str(uuid4()), "question_id": "q1", "response": {"answer": "4"}},
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "NOT_STARTED"


@pytest.mark.asyncio
@pytest.mark.parametrize("elapsed", [-1, 86_401])
async def test_autosave_rejects_out_of_bounds_elapsed(candidate_client, elapsed):
    client, _ = candidate_client
    response = await client.post(
        "/api/v1/candidate/autosave",
        json={
            "assessment_id": str(uuid4()),
            "question_id": "q1",
            "response": {"answer": "4"},
            "elapsed_seconds": elapsed,
        },
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_autosave_404_when_not_in_package(candidate_client, monkeypatch):
    client, _ = candidate_client

    async def autosave(session, candidate, save_data):
        raise AssessmentNotFoundError()

    monkeypatch.setattr(CandidateService, "autosave_response", autosave)
    response = await client.post(
        "/api/v1/candidate/autosave",
        json={
            "assessment_id": str(uuid4()),
            "question_id": "q1",
            "response": {"answer": "4"},
        },
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "Test not found"}


@pytest.mark.asyncio
async def test_submit_409_when_already_submitted(candidate_client, monkeypatch):
    client, _ = candidate_client
    assessment_id = uuid4()

    async def submit(session, candidate, aid, pending_responses=None, client_duration_seconds=None, **_kwargs):
        raise AssessmentAlreadySubmittedError()

    monkeypatch.setattr(CandidateService, "submit_test", submit)
    response = await client.post(f"/api/v1/candidate/test/{assessment_id}/submit")
    assert response.status_code == 409
    assert response.json() == {
        "detail": {
            "code": "ALREADY_SUBMITTED",
            "message": "Assessment already completed. Modifications are locked.",
        }
    }


@pytest.mark.asyncio
async def test_submit_passes_pending_responses_atomically(candidate_client, monkeypatch):
    client, _ = candidate_client
    assessment_id = uuid4()
    captured = {}

    async def submit(session, candidate, aid, pending_responses=None, client_duration_seconds=None, **_kwargs):
        captured["aid"] = aid
        captured["pending"] = pending_responses
        captured["client_duration"] = client_duration_seconds
        progress = SimpleNamespace(
            assessment_id=aid,
            status="COMPLETED",
            score=100.0,
            completed_at=SimpleNamespace(isoformat=lambda: "2026-09-17T12:00:00+00:00"),
        )
        return progress, False, "Acme Corp", "Module"

    monkeypatch.setattr(CandidateService, "submit_test", submit)

    async def _noop_score(*_a, **_k):
        return None

    monkeypatch.setattr(
        "app.api.v1.candidate.enqueue_finalize_and_score_ai",
        _noop_score,
    )
    response = await client.post(
        f"/api/v1/candidate/test/{assessment_id}/submit",
        json={
            "responses": [
                {
                    "assessment_id": str(assessment_id),
                    "question_id": "q1",
                    "response": {"answer": "4"},
                    "elapsed_seconds": 12.5,
                }
            ],
            "total_module_duration_seconds": 95.25,
        },
    )
    assert response.status_code == 200
    assert captured["client_duration"] == 95.25
    assert captured["pending"][0].elapsed_seconds == 12.5
    body = response.json()
    assert body["status"] == "COMPLETED"
    assert "score" not in body
    assert body["package_complete"] is False
    assert body["company_name"] == "Acme Corp"
    assert body["jd_scoring_queued"] is True
    assert captured["aid"] == assessment_id
    assert captured["pending"] is not None
    assert len(captured["pending"]) == 1
    assert captured["pending"][0].question_id == "q1"
    assert captured["pending"][0].response == {"answer": "4"}

