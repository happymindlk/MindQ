"""Deadline sweep: evaluate partially completed candidates as soon as close_time passes."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.services import assessment_expiry
from app.services.assessment_expiry import (
    DEADLINE_SWEEP_KEY_TTL_SECONDS,
    closed_package_candidates,
    deadline_sweep_key,
    list_recently_closed_packages,
    process_closed_package,
    sweep_closed_packages,
)

CLOSE = datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc)


class FakeRedis:
    """Minimal ``SET NX EX`` / ``DELETE`` store."""

    def __init__(self):
        self.keys: dict[str, int | None] = {}
        self.deleted: list[str] = []

    async def set(self, key, value, nx=False, ex=None):
        if nx and key in self.keys:
            return None
        self.keys[key] = ex
        return True

    async def delete(self, key):
        self.deleted.append(key)
        self.keys.pop(key, None)


def _all(rows):
    result = MagicMock()
    result.all.return_value = rows
    return result


def _session_factory(*sessions):
    """``SessionLocal()`` stand-in yielding the given sessions in order."""
    queue = list(sessions)

    def _factory():
        session = queue.pop(0)
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=None)
        return session

    return MagicMock(side_effect=_factory)


@pytest.fixture
def enqueue(monkeypatch):
    mock = AsyncMock()
    monkeypatch.setattr(assessment_expiry, "enqueue_refresh_report_synthesis", mock)
    return mock


@pytest.fixture
def finalize(monkeypatch):
    mock = AsyncMock(return_value=[])
    monkeypatch.setattr(assessment_expiry, "finalize_expired_assessment", mock)
    return mock


def test_sweep_key_changes_with_deadline():
    pid = uuid4()
    assert deadline_sweep_key(pid, CLOSE) != deadline_sweep_key(pid, CLOSE + timedelta(days=1))
    assert deadline_sweep_key(pid, CLOSE) == f"deadline-swept:{pid}:{int(CLOSE.timestamp())}"
    # Naive timestamps are treated as UTC.
    assert deadline_sweep_key(pid, CLOSE.replace(tzinfo=None)) == deadline_sweep_key(pid, CLOSE)


@pytest.mark.asyncio
async def test_recently_closed_query_filters_window_and_published():
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_all([(uuid4(), CLOSE)]))

    out = await list_recently_closed_packages(session)

    assert len(out) == 1
    sql = str(session.execute.await_args.args[0])
    assert "packages.close_time <= now()" in sql
    assert "packages.close_time > now() -" in sql
    assert "packages.status" in sql and "packages.is_active" in sql


@pytest.mark.asyncio
async def test_closed_package_candidates_classifies_in_one_query():
    partial, done, never, stuck = uuid4(), uuid4(), uuid4(), uuid4()
    session = AsyncMock()
    session.execute = AsyncMock(
        return_value=_all(
            [
                (partial, 5, 0, 7),  # 5 / 7 -> evaluate now
                (done, 7, 0, 7),  # complete: normal pipeline already ran
                (never, 0, 0, 7),  # 0 / 7 -> nothing to evaluate
                (stuck, 0, 1, 7),  # holds an IN_PROGRESS attempt
            ]
        )
    )

    with_in_progress, partial_ids = await closed_package_candidates(session, uuid4())

    assert with_in_progress == [stuck]
    assert partial_ids == [partial]
    assert session.execute.await_count == 1


@pytest.mark.asyncio
async def test_process_closed_package_finalizes_stuck_timers_and_queues_partials(
    monkeypatch, enqueue, finalize
):
    partial, stuck = uuid4(), uuid4()
    monkeypatch.setattr(
        assessment_expiry,
        "closed_package_candidates",
        AsyncMock(return_value=([stuck], [partial])),
    )
    # Legacy timed attempt (no expires_at) is finalized via the per-candidate path.
    finalize.return_value = [(stuck, uuid4())]
    session = AsyncMock()

    finalized, queued = await process_closed_package(session, uuid4())

    assert (finalized, queued) == (1, 1)
    finalize.assert_awaited_once_with(session, stuck, enqueue=True)
    enqueue.assert_awaited_once_with(partial, await_inline=False)


@pytest.mark.asyncio
async def test_sweep_claims_each_deadline_once(monkeypatch, enqueue, finalize):
    pkg = uuid4()
    partial = uuid4()
    monkeypatch.setattr(
        assessment_expiry,
        "list_recently_closed_packages",
        AsyncMock(return_value=[(pkg, CLOSE)]),
    )
    monkeypatch.setattr(
        assessment_expiry,
        "closed_package_candidates",
        AsyncMock(return_value=([], [partial])),
    )
    monkeypatch.setattr(
        assessment_expiry,
        "SessionLocal",
        _session_factory(AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock()),
    )
    redis = FakeRedis()

    first = await sweep_closed_packages(redis)
    second = await sweep_closed_packages(redis)

    assert first == {"packages": 1, "finalized": 0, "queued": 1}
    assert second == {"packages": 0, "finalized": 0, "queued": 0}
    enqueue.assert_awaited_once_with(partial, await_inline=False)
    assert redis.keys == {deadline_sweep_key(pkg, CLOSE): DEADLINE_SWEEP_KEY_TTL_SECONDS}


@pytest.mark.asyncio
async def test_sweep_releases_claim_on_failure(monkeypatch, enqueue):
    pkg = uuid4()
    monkeypatch.setattr(
        assessment_expiry,
        "list_recently_closed_packages",
        AsyncMock(return_value=[(pkg, CLOSE)]),
    )
    monkeypatch.setattr(
        assessment_expiry,
        "process_closed_package",
        AsyncMock(side_effect=RuntimeError("db down")),
    )
    monkeypatch.setattr(
        assessment_expiry, "SessionLocal", _session_factory(AsyncMock(), AsyncMock())
    )
    redis = FakeRedis()

    out = await sweep_closed_packages(redis)

    assert out["packages"] == 0
    assert redis.deleted == [deadline_sweep_key(pkg, CLOSE)]
    assert redis.keys == {}  # next tick retries


@pytest.mark.asyncio
async def test_sweep_ignores_packages_not_yet_closed(monkeypatch, enqueue, finalize):
    """The query only returns past deadlines; an empty list means no work."""
    monkeypatch.setattr(
        assessment_expiry, "list_recently_closed_packages", AsyncMock(return_value=[])
    )
    monkeypatch.setattr(assessment_expiry, "SessionLocal", _session_factory(AsyncMock()))
    redis = FakeRedis()

    assert await sweep_closed_packages(redis) == {"packages": 0, "finalized": 0, "queued": 0}
    enqueue.assert_not_awaited()
    assert redis.keys == {}


def test_closed_package_sweep_is_registered_as_cron():
    from app.jobs.tasks import TASK_FUNCTIONS, task_sweep_closed_packages
    from app.jobs.worker import WorkerSettings

    assert task_sweep_closed_packages in TASK_FUNCTIONS
    names = {getattr(job, "name", "") for job in WorkerSettings.cron_jobs}
    assert any("task_sweep_closed_packages" in n for n in names)
