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


@pytest.mark.asyncio
async def test_load_module_progress_reports_answered_over_total_questions():
    """5 / 7 modules done; one time-up module shows 7 / 10 questions answered."""
    pkg_id, cand_id = uuid4(), uuid4()
    modules = [
        SimpleNamespace(id=uuid4(), package_id=pkg_id, title=f"M{i}", position=i, total_questions=10)
        for i in range(7)
    ]
    start = NOW - timedelta(days=1)
    progress = [
        SimpleNamespace(
            candidate_id=cand_id, assessment_id=m.id, status="COMPLETED",
            completed_at=start, expires_at=start + timedelta(hours=1), overtime=False,
        )
        for m in modules[:4]
    ] + [
        SimpleNamespace(
            candidate_id=cand_id, assessment_id=modules[4].id, status="COMPLETED",
            completed_at=start, expires_at=start, overtime=False,
        )
    ]
    answered = [(cand_id, m.id, 10) for m in modules[:4]] + [(cand_id, modules[4].id, 7)]
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[_all(modules), _all(progress), _all(answered)])

    index = await load_module_progress(
        session,
        [SimpleNamespace(id=cand_id, package_id=pkg_id)],
        {pkg_id: NOW - timedelta(hours=1)},
        now=NOW,
    )

    rows = index.for_candidate(cand_id)
    assert [r.status for r in rows] == ["completed"] * 4 + ["time_up", "not_started", "not_started"]
    assert (rows[4].answered_questions, rows[4].total_questions) == (7, 10)
    assert (rows[6].answered_questions, rows[6].total_questions) == (0, 10)
    assert completed_module_count(rows) == 5
    assert not index.has_running_timer(cand_id)

    # Totals come from jsonb_array_length (no JSONB load); answered skips JSON nulls.
    totals_sql = str(session.execute.await_args_list[0].args[0])
    answered_sql = str(session.execute.await_args_list[2].args[0])
    assert "jsonb_array_length" in totals_sql
    assert "jsonb_typeof" in answered_sql


@pytest.mark.asyncio
async def test_load_module_progress_without_candidates_skips_queries():
    session = AsyncMock()
    index = await load_module_progress(session, [])
    assert index.for_candidate(uuid4()) == []
    session.execute.assert_not_called()
