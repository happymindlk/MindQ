"""Deadline-aware completion: Incomplete status, time-up, Not started, question counts."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.services.package_completion import (
    candidate_completion,
    completed_module_count,
    deadline_passed,
    is_running_timer,
    load_candidate_modules,
    load_module_progress,
    module_display_status,
    report_eligible,
)

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)


def _prog(status="COMPLETED", *, completed_at=None, expires_at=None, overtime=False):
    return SimpleNamespace(
        status=status, completed_at=completed_at, expires_at=expires_at, overtime=overtime
    )


# --- deadline ---------------------------------------------------------------


def test_deadline_passed_handles_none_naive_and_future():
    assert deadline_passed(None, NOW) is False
    assert deadline_passed(NOW - timedelta(seconds=1), NOW) is True
    assert deadline_passed(NOW, NOW) is True
    assert deadline_passed(NOW + timedelta(hours=1), NOW) is False
    assert deadline_passed(datetime(2026, 12, 1, 12, 0), NOW) is True  # naive = UTC


# --- candidate status -------------------------------------------------------


def test_deadline_passed_with_partial_completion_is_incomplete():
    assert (
        candidate_completion(completed=5, total=7, logged_in=True, deadline_passed=True)
        == "incomplete"
    )


def test_no_deadline_never_incomplete():
    assert candidate_completion(completed=5, total=7, logged_in=True) == "in_progress"
    assert candidate_completion(completed=0, total=7, logged_in=False) == "invited"


def test_all_modules_done_is_completed_even_after_deadline():
    assert (
        candidate_completion(completed=7, total=7, logged_in=True, deadline_passed=True)
        == "completed"
    )


def test_running_timer_defers_incomplete():
    assert (
        candidate_completion(
            completed=5,
            total=7,
            logged_in=True,
            deadline_passed=True,
            has_running_timer=True,
        )
        == "in_progress"
    )


def test_report_eligibility():
    assert report_eligible("completed", 7) is True
    assert report_eligible("incomplete", 5) is True
    assert report_eligible("incomplete", 0) is False
    assert report_eligible("in_progress", 5) is False
    assert report_eligible("invited", 0) is False


# --- per-module status ------------------------------------------------------


def test_time_up_module_counts_as_completed():
    """Expiry sweep finalizes at ``expires_at`` → time_up, counted toward X."""
    expires = NOW - timedelta(minutes=10)
    swept = _prog(completed_at=expires, expires_at=expires)
    late = _prog(completed_at=NOW, expires_at=expires, overtime=True)
    assert module_display_status(swept) == "time_up"
    assert module_display_status(late) == "time_up"
    assert module_display_status(_prog(completed_at=expires - timedelta(minutes=1), expires_at=expires)) == "completed"


def test_unstarted_module_is_not_started():
    assert module_display_status(None) == "not_started"
    assert module_display_status(_prog("NOT_STARTED")) == "not_started"
    assert module_display_status(_prog("IN_PROGRESS")) == "in_progress"


def test_untimed_module_finished_at_deadline_is_time_up():
    close = NOW - timedelta(hours=1)
    assert module_display_status(_prog(completed_at=close), close) == "time_up"
    assert module_display_status(_prog(completed_at=close - timedelta(hours=1)), close) == "completed"


# --- 32/32 auto-submit ------------------------------------------------------


def test_fully_answered_timer_auto_submit_is_completed():
    """Candidate answered 32/32 and waited for the timer: Completed, not Time up."""
    expires = NOW - timedelta(minutes=10)
    swept = _prog(completed_at=expires, expires_at=expires)
    late = _prog(completed_at=NOW, expires_at=expires, overtime=True)
    assert module_display_status(swept, answered=32, total=32) == "completed"
    assert module_display_status(late, answered=32, total=32) == "completed"
    assert module_display_status(swept, answered=33, total=32) == "completed"


def test_partially_answered_timer_auto_submit_stays_time_up():
    expires = NOW - timedelta(minutes=10)
    swept = _prog(completed_at=expires, expires_at=expires)
    assert module_display_status(swept, answered=20, total=32) == "time_up"
    assert module_display_status(swept, answered=0, total=0) == "time_up"
    assert module_display_status(swept, answered=None, total=None) == "time_up"


def test_fully_answered_untimed_module_at_package_deadline_is_completed():
    close = NOW - timedelta(hours=1)
    assert module_display_status(_prog(completed_at=close), close, answered=10, total=10) == "completed"
    assert module_display_status(_prog(completed_at=close), close, answered=9, total=10) == "time_up"


def test_answered_counts_never_promote_unfinalized_attempts():
    assert module_display_status(_prog("IN_PROGRESS"), answered=32, total=32) == "in_progress"
    assert module_display_status(None, answered=32, total=32) == "not_started"


def test_all_modules_auto_submitted_makes_candidate_completed():
    """Overall status: every module finalized by the timer → Completed, never Incomplete."""
    assert (
        candidate_completion(completed=3, total=3, logged_in=True, deadline_passed=True)
        == "completed"
    )


def test_is_running_timer():
    assert is_running_timer(_prog("IN_PROGRESS", expires_at=NOW + timedelta(minutes=1)), NOW)
    assert not is_running_timer(_prog("IN_PROGRESS", expires_at=NOW - timedelta(minutes=1)), NOW)
    assert not is_running_timer(_prog("IN_PROGRESS"), NOW)  # untimed
    assert not is_running_timer(_prog("COMPLETED", expires_at=NOW + timedelta(minutes=1)), NOW)


# --- batched question progress ------------------------------------------------


def _all(rows):
    res = MagicMock()
    res.all.return_value = rows
    return res


def _row(cand_id, pkg_id, m, *, status=None, completed_at=None, expires_at=None,
         answered=0, close_time=None, db_now=NOW):
    return SimpleNamespace(
        candidate_id=cand_id,
        assessment_id=m.id,
        package_id=pkg_id,
        title=m.title,
        position=m.position,
        total_questions=m.total_questions,
        status=status,
        expires_at=expires_at,
        completed_at=completed_at,
        overtime=False,
        answered=answered,
        close_time=close_time,
        db_now=db_now,
    )


@pytest.mark.asyncio
async def test_load_module_progress_reports_answered_over_total_questions():
    """5 / 7 modules done; one time-up module shows 7 / 10, in ONE round trip."""
    pkg_id, cand_id = uuid4(), uuid4()
    modules = [
        SimpleNamespace(id=uuid4(), title=f"M{i}", position=i, total_questions=10)
        for i in range(7)
    ]
    start = NOW - timedelta(days=1)
    close = NOW - timedelta(hours=1)
    rows = [
        _row(cand_id, pkg_id, m, status="COMPLETED", completed_at=start,
             expires_at=start + timedelta(hours=1), answered=10, close_time=close)
        for m in modules[:4]
    ]
    # Time-up: the sweep stamps completed_at = expires_at.
    rows.append(_row(cand_id, pkg_id, modules[4], status="COMPLETED", completed_at=start,
                     expires_at=start, answered=7, close_time=close))
    rows += [_row(cand_id, pkg_id, m, close_time=close) for m in modules[5:]]
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_all(list(reversed(rows))))

    index = await load_module_progress(session, [SimpleNamespace(id=cand_id, package_id=pkg_id)])

    out = index.for_candidate(cand_id)
    assert [r.status for r in out] == ["completed"] * 4 + ["time_up", "not_started", "not_started"]
    assert (out[4].answered_questions, out[4].total_questions) == (7, 10)
    assert (out[6].answered_questions, out[6].total_questions) == (0, 10)
    assert completed_module_count(out) == 5
    assert not index.has_running_timer(cand_id)

    assert session.execute.await_count == 1
    sql = str(session.execute.await_args.args[0])
    # Question totals: computed once per assessment inside a MATERIALIZED CTE.
    assert "MATERIALIZED" in sql and "jsonb_array_length" in sql
    # Answered counts skip JSON nulls; deadline + DB clock ride along.
    assert "jsonb_typeof" in sql and "packages.close_time" in sql and "now()" in sql


@pytest.mark.asyncio
async def test_running_timer_uses_database_clock():
    pkg_id, cand_id = uuid4(), uuid4()
    m = SimpleNamespace(id=uuid4(), title="Timed", position=0, total_questions=5)
    db_now = datetime(2030, 1, 1, tzinfo=timezone.utc)
    row = _row(cand_id, pkg_id, m, status="IN_PROGRESS",
               expires_at=db_now + timedelta(minutes=5), db_now=db_now)
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_all([row]))

    index = await load_module_progress(session, [SimpleNamespace(id=cand_id, package_id=pkg_id)])

    # App clock (2026) would also say "running"; the DB clock decides.
    assert index.has_running_timer(cand_id)
    row.expires_at = db_now - timedelta(seconds=1)
    index = await load_module_progress(session, [SimpleNamespace(id=cand_id, package_id=pkg_id)])
    assert not index.has_running_timer(cand_id)


@pytest.mark.asyncio
async def test_load_candidate_modules_resolves_package_in_sql():
    pkg_id, cand_id = uuid4(), uuid4()
    m = SimpleNamespace(id=uuid4(), title="Only", position=0, total_questions=3)
    session = AsyncMock()
    session.execute = AsyncMock(
        return_value=_all([_row(cand_id, pkg_id, m, status="COMPLETED",
                                completed_at=NOW, answered=3)])
    )

    out = await load_candidate_modules(session, cand_id)

    assert [(r.status, r.answered_questions, r.total_questions) for r in out] == [("completed", 3, 3)]
    sql = str(session.execute.await_args.args[0])
    assert "SELECT candidates.package_id" in sql
    assert session.execute.await_count == 1


@pytest.mark.asyncio
async def test_load_module_progress_without_candidates_skips_queries():
    session = AsyncMock()
    index = await load_module_progress(session, [])
    assert index.for_candidate(uuid4()) == []
    session.execute.assert_not_called()
