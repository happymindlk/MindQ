"""Ops GET /admin/candidates: candidate_overview rows served behind the ops JWT."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api.v1.admin_ops import router as admin_router
from app.auth import HRUserContext, get_current_ops_user
from app.database import get_db


def _client(session: AsyncMock, *, ops: bool = True) -> TestClient:
    application = FastAPI()
    application.include_router(admin_router, prefix="/admin")

    async def _db():
        yield session

    async def _ops():
        if not ops:
            raise HTTPException(status_code=403, detail="Operations role required")
        return HRUserContext(user_id=uuid4(), corporate_id=uuid4(), role="admin")

    application.dependency_overrides[get_db] = _db
    application.dependency_overrides[get_current_ops_user] = _ops
    return TestClient(application)


def _row(package_id):
    return {
        "id": uuid4(),
        "corporate_id": uuid4(),
        "package_id": package_id,
        "full_name": "Ada Candidate",
        "email": "ada@example.com",
        "access_code": "ABC123",
        "logged_in_at": None,
        "created_at": datetime(2026, 11, 1, tzinfo=timezone.utc),
        "package_title": "Suite",
        "total_assessments": 3,
        "completed_assessments": 2,
        "technical_score": Decimal("71.5"),
        "avg_score": Decimal("71.5"),
        "evaluated": False,
        "completed_at": None,
    }


def _session(rows):
    result = MagicMock()
    result.mappings.return_value.all.return_value = rows
    session = AsyncMock()
    session.execute = AsyncMock(return_value=result)
    return session


def _scalar(value):
    result = MagicMock()
    result.scalar_one_or_none.return_value = value
    return result


def _all(rows):
    result = MagicMock()
    result.all.return_value = rows
    return result


def _package_session(rows, *, close_time=None, assessments=(), progress=(), answered=()):
    """Overview rows → close_time → module assessments → progress → answered."""
    overview = MagicMock()
    overview.mappings.return_value.all.return_value = rows
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[
            overview,
            _scalar(close_time),
            _all(list(assessments)),
            _all(list(progress)),
            _all(list(answered)),
        ]
    )
    return session


def test_lists_candidates_filtered_by_package():
    package_id = uuid4()
    session = _package_session([_row(package_id)])

    res = _client(session).get(f"/admin/candidates?package_id={package_id}")

    assert res.status_code == 200
    body = res.json()
    assert len(body) == 1
    assert body[0]["package_id"] == str(package_id)
    assert body[0]["avg_score"] == 71.5
    assert body[0]["completed_assessments"] == 2
    # No deadline: 2/3 stays In Progress (``scoring``), no report yet.
    assert body[0]["pipeline_status"] == "scoring"
    assert body[0]["deadline_passed"] is False
    assert body[0]["report_available"] is False
    params = session.execute.await_args_list[0].args[1]
    assert params == {"package_id": str(package_id)}


def _module(package_id, title, position, total_questions):
    return SimpleNamespace(
        id=uuid4(),
        package_id=package_id,
        title=title,
        position=position,
        total_questions=total_questions,
    )


def _prog(candidate_id, assessment_id, status, *, expires_at=None, completed_at=None, overtime=False):
    return SimpleNamespace(
        candidate_id=candidate_id,
        assessment_id=assessment_id,
        status=status,
        expires_at=expires_at,
        completed_at=completed_at,
        overtime=overtime,
    )


def test_lists_incomplete_candidate_after_deadline_with_question_counts():
    """Deadline passed with 5/7: Incomplete, Not started, time-up, 7/10 answered."""
    package_id = uuid4()
    row = _row(package_id)
    row.update(total_assessments=7, completed_assessments=5, logged_in_at=datetime(2026, 11, 1, tzinfo=timezone.utc))
    modules = [_module(package_id, f"M{i}", i, 10) for i in range(7)]
    deadline = datetime.now(timezone.utc) - timedelta(days=1)
    start = deadline - timedelta(days=2)
    progress = [
        _prog(row["id"], m.id, "COMPLETED", completed_at=start + timedelta(minutes=5), expires_at=start + timedelta(minutes=30))
        for m in modules[:4]
    ]
    # Module 5 ran out of time: the sweep stamps completed_at = expires_at.
    progress.append(
        _prog(row["id"], modules[4].id, "COMPLETED", completed_at=start, expires_at=start)
    )
    answered = [(row["id"], m.id, 10) for m in modules[:4]] + [(row["id"], modules[4].id, 7)]
    session = _package_session(
        [row], close_time=deadline, assessments=modules, progress=progress, answered=answered
    )

    res = _client(session).get(f"/admin/candidates?package_id={package_id}")

    assert res.status_code == 200
    (body,) = res.json()
    assert body["pipeline_status"] == "incomplete"
    assert body["deadline_passed"] is True
    assert body["report_available"] is True
    statuses = [m["status"] for m in body["assessments"]]
    assert statuses == ["completed"] * 4 + ["time_up", "not_started", "not_started"]
    time_up = body["assessments"][4]
    assert (time_up["answered_questions"], time_up["total_questions"]) == (7, 10)
    assert body["assessments"][5]["answered_questions"] == 0


def test_running_timer_keeps_candidate_in_progress_after_deadline():
    package_id = uuid4()
    row = _row(package_id)
    module = _module(package_id, "Timed", 0, 10)
    now = datetime.now(timezone.utc)
    session = _package_session(
        [row],
        close_time=now - timedelta(minutes=1),
        assessments=[module],
        progress=[_prog(row["id"], module.id, "IN_PROGRESS", expires_at=now + timedelta(minutes=5))],
    )

    (body,) = _client(session).get(f"/admin/candidates?package_id={package_id}").json()

    assert body["pipeline_status"] == "scoring"
    assert body["assessments"][0]["status"] == "in_progress"


def test_lists_all_candidates_without_filter():
    session = _session([])

    res = _client(session).get("/admin/candidates")

    assert res.status_code == 200
    assert res.json() == []
    assert session.execute.await_args.args[1] == {"package_id": None}


def test_rejects_non_ops_user():
    session = _session([])

    res = _client(session, ops=False).get("/admin/candidates")

    assert res.status_code == 403
    session.execute.assert_not_called()


def _result(rows):
    result = MagicMock()
    result.mappings.return_value.all.return_value = rows
    result.mappings.return_value.first.return_value = rows[0] if rows else None
    return result


def test_scorecard_returns_all_sections():
    package_id = uuid4()
    candidate = _row(package_id)
    assessment_id = uuid4()
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[
            _result([candidate]),
            _result([{
                "payload": {"summary": "ok"},
                "status": "ok",
                "generated_at": datetime(2026, 11, 2, tzinfo=timezone.utc),
            }]),
            _result([{"id": assessment_id, "title": "Logic", "position": 0, "questions": [{"id": "q1"}]}]),
            _result([{"assessment_id": assessment_id, "question_id": "q1", "response": {"value": "a"}}]),
            _result([{
                "assessment_id": assessment_id,
                "status": "COMPLETED",
                "score": Decimal("80.00"),
                "completed_at": None,
                "expires_at": None,
                "overtime": False,
            }]),
            _scalar(None),
        ]
    )

    res = _client(session).get(f"/admin/candidates/{candidate['id']}/scorecard")

    assert res.status_code == 200
    body = res.json()
    assert body["candidate"]["id"] == str(candidate["id"])
    assert body["evaluation"]["payload"] == {"summary": "ok"}
    assert body["assessments"][0]["questions"] == [{"id": "q1"}]
    assert body["responses"][0]["response"] == {"value": "a"}
    assert body["progress"][0]["score"] == 80.0
    assert body["progress"][0]["display_status"] == "completed"
    assert body["progress"][0]["answered_questions"] == 1
    assert body["progress"][0]["total_questions"] == 1
    assert "expires_at" not in body["progress"][0]
    # Assessments are looked up by the candidate's package.
    assert session.execute.await_args_list[2].args[1] == {"package_id": str(package_id)}


def test_scorecard_without_evaluation_returns_null():
    candidate = _row(uuid4())
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[
            _result([candidate]),
            _result([]),
            _result([]),
            _result([]),
            _result([]),
            _scalar(None),
        ]
    )

    res = _client(session).get(f"/admin/candidates/{candidate['id']}/scorecard")

    assert res.status_code == 200
    assert res.json()["evaluation"] is None
    assert res.json()["progress"] == []


def test_scorecard_unknown_candidate_is_404():
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_result([]))

    res = _client(session).get(f"/admin/candidates/{uuid4()}/scorecard")

    assert res.status_code == 404
    assert session.execute.await_count == 1


def test_scorecard_rejects_non_ops_user():
    session = AsyncMock()

    res = _client(session, ops=False).get(f"/admin/candidates/{uuid4()}/scorecard")

    assert res.status_code == 403
    session.execute.assert_not_called()
