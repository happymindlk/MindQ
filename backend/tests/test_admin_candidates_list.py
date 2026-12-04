"""Ops GET /admin/candidates: candidate_overview rows served behind the ops JWT."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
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


def _row(package_id, **overrides):
    row = {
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
        # Joined by the single overview query (consumed, never returned).
        "package_close_time": None,
        "db_now": NOW,
        "has_running_timer": False,
    }
    row.update(overrides)
    return row


NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


def _session(rows):
    result = MagicMock()
    result.mappings.return_value.all.return_value = rows
    session = AsyncMock()
    session.execute = AsyncMock(return_value=result)
    return session


def test_lists_candidates_filtered_by_package():
    package_id = uuid4()
    session = _session([_row(package_id)])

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
    # Helper columns never leak; modules are lazy-loaded separately.
    assert "db_now" not in body[0] and "package_close_time" not in body[0]
    assert body[0]["assessments"] == []
    # One round trip: overview + deadline + running-timer flag together.
    assert session.execute.await_count == 1
    stmt, params = session.execute.await_args.args
    # A package list is complete: no implicit page size.
    assert params == {"package_id": str(package_id), "limit": None, "offset": 0}
    sql = str(stmt)
    assert "pk.close_time" in sql and "has_running_timer" in sql


def test_lists_incomplete_candidate_after_deadline():
    """Deadline passed with 5/7: Incomplete with a downloadable report, 1 query."""
    package_id = uuid4()
    row = _row(
        package_id,
        total_assessments=7,
        completed_assessments=5,
        logged_in_at=NOW - timedelta(days=3),
        package_close_time=NOW - timedelta(hours=1),
    )
    session = _session([row])

    (body,) = _client(session).get(f"/admin/candidates?package_id={package_id}").json()

    assert body["pipeline_status"] == "incomplete"
    assert body["deadline_passed"] is True
    assert body["report_available"] is True
    assert session.execute.await_count == 1


def test_incomplete_without_finished_modules_has_no_report():
    package_id = uuid4()
    row = _row(
        package_id,
        completed_assessments=0,
        package_close_time=NOW - timedelta(hours=1),
    )
    (body,) = _client(_session([row])).get(f"/admin/candidates?package_id={package_id}").json()
    assert body["pipeline_status"] == "incomplete"
    assert body["report_available"] is False


def test_running_timer_keeps_candidate_in_progress_after_deadline():
    package_id = uuid4()
    row = _row(
        package_id,
        package_close_time=NOW - timedelta(minutes=1),
        has_running_timer=True,
    )
    (body,) = _client(_session([row])).get(f"/admin/candidates?package_id={package_id}").json()
    assert body["pipeline_status"] == "scoring"
    assert body["report_available"] is False


def test_deadline_uses_database_clock():
    """``db_now`` (not the app clock) decides whether the deadline passed."""
    package_id = uuid4()
    row = _row(
        package_id,
        package_close_time=NOW + timedelta(minutes=5),
        db_now=NOW,
    )
    (body,) = _client(_session([row])).get(f"/admin/candidates?package_id={package_id}").json()
    assert body["deadline_passed"] is False
    assert body["pipeline_status"] == "scoring"


def test_lists_all_candidates_without_filter_still_gets_statuses():
    rows = [
        _row(uuid4(), completed_assessments=1, package_close_time=NOW - timedelta(hours=1)),
        _row(uuid4(), completed_assessments=3),
    ]
    session = _session(rows)

    res = _client(session).get("/admin/candidates")

    assert res.status_code == 200
    assert [r["pipeline_status"] for r in res.json()] == ["incomplete", "completed"]
    assert session.execute.await_args.args[1] == {
        "package_id": None,
        "limit": 500,
        "offset": 0,
    }
    assert session.execute.await_count == 1


def test_lists_empty_without_filter():
    session = _session([])
    res = _client(session).get("/admin/candidates")
    assert res.status_code == 200
    assert res.json() == []


def test_rejects_non_ops_user():
    session = _session([])

    res = _client(session, ops=False).get("/admin/candidates")

    assert res.status_code == 403
    session.execute.assert_not_called()


def _module_row(candidate_id, package_id, title, position, status=None, *, answered=0,
                total=10, expires_at=None, completed_at=None, overtime=False):
    return SimpleNamespace(
        candidate_id=candidate_id,
        assessment_id=uuid4(),
        package_id=package_id,
        title=title,
        position=position,
        total_questions=total,
        status=status,
        expires_at=expires_at,
        completed_at=completed_at,
        overtime=overtime,
        answered=answered,
        close_time=NOW - timedelta(days=1),
        db_now=NOW,
    )


def _all(rows):
    result = MagicMock()
    result.all.return_value = rows
    return result


def test_candidate_modules_endpoint_single_query_with_question_counts():
    cand_id, pkg_id = uuid4(), uuid4()
    start = NOW - timedelta(days=2)
    rows = [
        _module_row(cand_id, pkg_id, f"M{i}", i, "COMPLETED", answered=10,
                    completed_at=start, expires_at=start + timedelta(hours=1))
        for i in range(4)
    ]
    # Time-up: finalized by the sweep at its own timer deadline.
    rows.append(
        _module_row(cand_id, pkg_id, "M4", 4, "COMPLETED", answered=7,
                    completed_at=start, expires_at=start)
    )
    rows += [_module_row(cand_id, pkg_id, f"M{i}", i) for i in (5, 6)]
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_all(rows))

    res = _client(session).get(f"/admin/candidates/{cand_id}/modules")

    assert res.status_code == 200
    body = res.json()
    assert [m["status"] for m in body] == ["completed"] * 4 + ["time_up", "not_started", "not_started"]
    assert (body[4]["answered_questions"], body[4]["total_questions"]) == (7, 10)
    assert body[5]["answered_questions"] == 0
    assert session.execute.await_count == 1
    sql = str(session.execute.await_args.args[0])
    assert "MATERIALIZED" in sql and "candidates.deleted_at IS NULL" in sql


def test_candidate_modules_unknown_candidate_is_empty():
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_all([]))
    res = _client(session).get(f"/admin/candidates/{uuid4()}/modules")
    assert res.status_code == 200
    assert res.json() == []


def test_candidate_modules_rejects_non_ops_user():
    session = AsyncMock()
    res = _client(session, ops=False).get(f"/admin/candidates/{uuid4()}/modules")
    assert res.status_code == 403
    session.execute.assert_not_called()


def _result(rows):
    result = MagicMock()
    result.mappings.return_value.all.return_value = rows
    result.mappings.return_value.first.return_value = rows[0] if rows else None
    return result


def _scorecard_row(candidate, *, evaluation=None, assessments=(), responses=(), progress=()):
    """One ``_SCORECARD_SQL`` row: overview columns plus jsonb child arrays."""
    return {
        **candidate,
        "evaluation_found": evaluation is not None,
        "evaluation_payload": (evaluation or {}).get("payload"),
        "evaluation_status": (evaluation or {}).get("status"),
        "evaluation_generated_at": (evaluation or {}).get("generated_at"),
        "scorecard_assessments": list(assessments),
        "scorecard_responses": list(responses),
        "scorecard_progress": list(progress),
    }


def test_scorecard_returns_all_sections_in_one_query():
    package_id = uuid4()
    candidate = _row(package_id)
    assessment_id = uuid4()
    session = AsyncMock()
    # Child rows arrive as decoded jsonb: uuids and timestamps are strings.
    session.execute = AsyncMock(
        return_value=_result([
            _scorecard_row(
                candidate,
                evaluation={
                    "payload": {"summary": "ok"},
                    "status": "ok",
                    "generated_at": datetime(2026, 11, 2, tzinfo=timezone.utc),
                },
                assessments=[{
                    "id": str(assessment_id),
                    "title": "Logic",
                    "position": 0,
                    "questions": [{"id": "q1"}],
                }],
                responses=[{
                    "assessment_id": str(assessment_id),
                    "question_id": "q1",
                    "response": {"value": "a"},
                }],
                progress=[{
                    "assessment_id": str(assessment_id),
                    "status": "COMPLETED",
                    "score": 80.0,
                    "completed_at": "2026-11-01T09:30:00.123+00:00",
                    "expires_at": None,
                    "overtime": False,
                }],
            )
        ])
    )

    res = _client(session).get(f"/admin/candidates/{candidate['id']}/scorecard")

    assert res.status_code == 200
    body = res.json()
    assert session.execute.await_count == 1
    sql = str(session.execute.await_args.args[0])
    assert "a.package_id = o.package_id" in sql
    assert "left join lateral" in sql
    assert session.execute.await_args.args[1] == {"candidate_id": str(candidate["id"])}
    assert body["candidate"]["id"] == str(candidate["id"])
    assert not any(k.startswith(("evaluation_", "scorecard_")) for k in body["candidate"])
    assert body["evaluation"]["payload"] == {"summary": "ok"}
    assert body["assessments"][0]["id"] == str(assessment_id)
    assert body["assessments"][0]["questions"] == [{"id": "q1"}]
    assert body["responses"][0]["response"] == {"value": "a"}
    assert body["progress"][0]["score"] == 80.0
    assert body["progress"][0]["completed_at"].startswith("2026-11-01T09:30:00.123")
    assert body["progress"][0]["display_status"] == "completed"
    assert body["progress"][0]["answered_questions"] == 1
    assert body["progress"][0]["total_questions"] == 1
    assert "expires_at" not in body["progress"][0]


def test_scorecard_running_timer_uses_parsed_expiry():
    candidate = _row(uuid4())
    assessment_id = uuid4()
    session = AsyncMock()
    session.execute = AsyncMock(
        return_value=_result([
            _scorecard_row(
                candidate,
                assessments=[{"id": str(assessment_id), "title": "SQL", "position": 0,
                              "questions": [{"id": "q1"}, {"id": "q2"}]}],
                progress=[{
                    "assessment_id": str(assessment_id),
                    "status": "IN_PROGRESS",
                    "score": None,
                    "completed_at": None,
                    "expires_at": "2999-01-01T00:00:00+00:00",
                    "overtime": False,
                }],
            )
        ])
    )

    res = _client(session).get(f"/admin/candidates/{candidate['id']}/scorecard")

    assert res.status_code == 200
    progress = res.json()["progress"][0]
    assert progress["display_status"] == "in_progress"
    assert (progress["answered_questions"], progress["total_questions"]) == (0, 2)


def test_scorecard_without_evaluation_returns_null():
    candidate = _row(uuid4())
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_result([_scorecard_row(candidate)]))

    res = _client(session).get(f"/admin/candidates/{candidate['id']}/scorecard")

    assert res.status_code == 200
    assert res.json()["evaluation"] is None
    assert res.json()["progress"] == []
    assert res.json()["assessments"] == []


def test_scorecard_evaluation_with_null_payload_is_kept():
    candidate = _row(uuid4())
    session = AsyncMock()
    session.execute = AsyncMock(
        return_value=_result([
            _scorecard_row(candidate, evaluation={"payload": None, "status": "failed"})
        ])
    )

    res = _client(session).get(f"/admin/candidates/{candidate['id']}/scorecard")

    assert res.status_code == 200
    assert res.json()["evaluation"] == {
        "payload": None, "status": "failed", "generated_at": None,
    }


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


def test_unfiltered_list_is_paged_newest_first():
    session = _session([])

    res = _client(session).get("/admin/candidates?limit=50&offset=100")

    assert res.status_code == 200
    stmt, params = session.execute.await_args.args
    assert params == {"package_id": None, "limit": 50, "offset": 100}
    sql = " ".join(str(stmt).split())
    assert "order by o.created_at desc, o.id desc limit :limit offset :offset" in sql


def test_package_list_honours_explicit_limit():
    package_id = uuid4()
    session = _session([])

    _client(session).get(f"/admin/candidates?package_id={package_id}&limit=10")

    assert session.execute.await_args.args[1] == {
        "package_id": str(package_id),
        "limit": 10,
        "offset": 0,
    }


@pytest.mark.parametrize("query", ["limit=0", "limit=2001", "offset=-1"])
def test_rejects_out_of_range_paging(query):
    session = _session([])

    res = _client(session).get(f"/admin/candidates?{query}")

    assert res.status_code == 422
    session.execute.assert_not_called()
