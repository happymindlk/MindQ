"""POST /api/v1/admin/candidates/{id}/reset — wipe progress for retake."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.notifications import router as notifications_router
from app.auth import HRUserContext, get_current_hr_user
from app.database import get_db
from app.services.candidate_service import CandidateService, NOT_STARTED_STATUS


def _app(*, corporate_id, role: str = "hr") -> TestClient:
    application = FastAPI()
    application.include_router(notifications_router, prefix="/api/v1/admin/candidates")

    async def _db():
        yield AsyncMock()

    async def _hr():
        return HRUserContext(
            user_id=uuid4(),
            corporate_id=corporate_id,
            email="user@t.com",
            role=role,
        )

    application.dependency_overrides[get_db] = _db
    application.dependency_overrides[get_current_hr_user] = _hr
    return TestClient(application)


def _candidate(*, corporate_id, logged_in: bool = True):
    return SimpleNamespace(
        id=uuid4(),
        corporate_id=corporate_id,
        package_id=uuid4(),
        full_name="Ada Lovelace",
        email="ada@example.com",
        access_code="ABC-123",
        logged_in_at=datetime.now(timezone.utc) if logged_in else None,
        synthesis_attempt_count=3,
    )


def test_reset_returns_404_when_candidate_missing():
    corp = uuid4()
    with patch.object(CandidateService, "get_candidate", new=AsyncMock(return_value=None)):
        res = _app(corporate_id=corp).post(f"/api/v1/admin/candidates/{uuid4()}/reset")

    assert res.status_code == 404
    assert res.json() == {"detail": "Candidate not found"}


def test_reset_forbidden_for_cross_tenant_hr():
    caller_corp = uuid4()
    candidate = _candidate(corporate_id=uuid4())
    reset = AsyncMock()
    purge = MagicMock()

    with (
        patch.object(CandidateService, "get_candidate", new=AsyncMock(return_value=candidate)),
        patch.object(CandidateService, "reset_assessment", new=reset),
        patch("app.api.v1.notifications.storage_service.purge_cached_reports", new=purge),
    ):
        res = _app(corporate_id=caller_corp, role="hr").post(
            f"/api/v1/admin/candidates/{candidate.id}/reset"
        )

    assert res.status_code == 403
    assert res.json() == {"detail": "Forbidden"}
    reset.assert_not_awaited()
    purge.assert_not_called()


def test_reset_allows_ops_cross_tenant_and_purges_cache():
    caller_corp = uuid4()
    candidate = _candidate(corporate_id=uuid4())
    reset = AsyncMock(return_value=candidate)
    purge = MagicMock(return_value=2)

    with (
        patch.object(CandidateService, "get_candidate", new=AsyncMock(return_value=candidate)),
        patch.object(CandidateService, "reset_assessment", new=reset),
        patch("app.api.v1.notifications.storage_service.purge_cached_reports", new=purge),
    ):
        res = _app(corporate_id=caller_corp, role="admin").post(
            f"/api/v1/admin/candidates/{candidate.id}/reset"
        )

    assert res.status_code == 200
    body = res.json()
    assert body["success"] is True
    assert body["message"] == "Candidate assessment successfully reset"
    assert body["status"] == "NOT_STARTED"
    assert body["started_at"] is None
    assert isinstance(body.get("reset_at"), str) and body["reset_at"]
    reset.assert_awaited_once()
    purge.assert_called_once_with(candidate.corporate_id, candidate.id)


@pytest.mark.asyncio
async def test_reset_assessment_clears_child_rows_and_login():
    candidate = _candidate(corporate_id=uuid4(), logged_in=True)
    session = AsyncMock()
    session.execute = AsyncMock()
    session.commit = AsyncMock()
    session.refresh = AsyncMock()

    result = await CandidateService.reset_assessment(session, candidate)

    assert result is candidate
    assert candidate.logged_in_at is None
    # A capped candidate gets a fresh synthesis budget for the retake.
    assert candidate.synthesis_attempt_count == 0
    # progress FOR UPDATE, responses DELETE, progress UPDATE, reports DELETE,
    # evaluations DELETE
    assert session.execute.await_count == 5
    session.commit.assert_awaited_once()
    session.refresh.assert_awaited_once_with(candidate)

    # Progress UPDATE must reset to NOT_STARTED and clear the attempt deadline.
    # Lock order matches autosave/submit: progress rows are locked first.
    lock_sql = str(session.execute.await_args_list[0].args[0]).lower()
    assert "candidate_progress" in lock_sql and "for update" in lock_sql
    assert "candidate_responses" in str(session.execute.await_args_list[1].args[0])

    progress_stmt = session.execute.await_args_list[2].args[0]
    compiled = progress_stmt.compile()
    params = compiled.params
    assert params.get("status") == NOT_STARTED_STATUS or NOT_STARTED_STATUS in str(progress_stmt)
    assert "expires_at" in params
    assert params.get("expires_at") is None
    assert params.get("started_at") is None
    assert params.get("completed_at") is None

    report_sql = str(session.execute.await_args_list[3].args[0])
    evaluation_sql = str(session.execute.await_args_list[4].args[0])
    assert "candidate_reports" in report_sql
    assert "candidate_evaluations" in evaluation_sql


@pytest.mark.asyncio
async def test_reset_assessment_deletes_candidate_responses_for_clean_reopen():
    """Reset must DELETE ``candidate_responses`` so reopen starts with 0 answers."""
    candidate = _candidate(corporate_id=uuid4(), logged_in=True)
    session = AsyncMock()
    session.execute = AsyncMock()
    session.commit = AsyncMock()
    session.refresh = AsyncMock()

    await CandidateService.reset_assessment(session, candidate)

    responses_stmt = session.execute.await_args_list[1].args[0]
    responses_sql = str(responses_stmt).lower()
    assert "candidate_responses" in responses_sql
    assert "delete" in responses_sql

    # After the wipe, a reopen hydration must see an empty answer map.
    empty_result = MagicMock()
    empty_result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=empty_result)
    answers = await CandidateService.get_saved_answers(
        session, candidate.id, uuid4()
    )
    assert answers == {}
