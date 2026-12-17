"""Report synthesis reliability: one owner, run lock, bounded deadline, refunds."""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import admin_ops
from app.api.v1.admin_ops import router as admin_router
from app.auth import HRUserContext, get_current_ops_user
from app.config import settings
from app.database import get_db
from app.exceptions import SynthesisCapExceeded
from app.jobs import settings as jobs_settings
from app.jobs import worker
from app.services import background, jd_scoring
from app.services.jd_scoring import (
    JdScoringService,
    acquire_synthesis_run_lock,
    release_synthesis_run_lock,
    synthesis_cache_key,
    synthesis_deadline_seconds,
)
from app.synthesis_limits import MAX_CANDIDATE_SYNTHESIS_ATTEMPTS
from tests.test_jd_scoring import (
    EVAL_STATUS_OK,
    VALID_SYNTHESIS,
    FakeSession,
    _patch_write_session,
    _scoring_kwargs,
)


# --- cap constant -----------------------------------------------------------------


def test_cap_message_is_derived_from_the_constant():
    assert MAX_CANDIDATE_SYNTHESIS_ATTEMPTS == 5
    assert jd_scoring.MAX_CANDIDATE_SYNTHESIS_ATTEMPTS == MAX_CANDIDATE_SYNTHESIS_ATTEMPTS
    assert f"maximum {MAX_CANDIDATE_SYNTHESIS_ATTEMPTS} synthesis attempts" in str(
        SynthesisCapExceeded()
    )


# --- deadline clamp -----------------------------------------------------------------


def test_synthesis_deadline_is_clamped_inside_the_arq_job_window(monkeypatch):
    monkeypatch.setattr(jd_scoring, "overall_deadline_seconds", lambda: 900.0)
    monkeypatch.setattr(settings, "ARQ_JOB_TIMEOUT", 300)
    assert synthesis_deadline_seconds() == 270.0

    monkeypatch.setattr(jd_scoring, "overall_deadline_seconds", lambda: 95.0)
    assert synthesis_deadline_seconds() == 95.0


# --- run lock -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_local_run_lock_excludes_a_second_holder_until_released():
    cid = uuid4()
    token = await acquire_synthesis_run_lock(cid, now=100.0)
    assert token
    assert await acquire_synthesis_run_lock(cid, now=101.0) is None

    await release_synthesis_run_lock(cid, "someone-else")
    assert await acquire_synthesis_run_lock(cid, now=102.0) is None

    await release_synthesis_run_lock(cid, token)
    assert await acquire_synthesis_run_lock(cid, now=103.0)


@pytest.mark.asyncio
async def test_local_run_lock_expires_after_its_ttl():
    cid = uuid4()
    assert await acquire_synthesis_run_lock(cid, now=0.0)
    ttl = jd_scoring.synthesis_run_lock_ttl_seconds()
    assert ttl > synthesis_deadline_seconds()
    assert await acquire_synthesis_run_lock(cid, now=float(ttl) + 1) is not None


class _FakeRedis:
    def __init__(self):
        self.store: dict[str, str] = {}
        self.set_calls: list[dict] = []

    async def set(self, key, value, *, ex=None, nx=False):
        self.set_calls.append({"key": key, "ex": ex, "nx": nx})
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    async def eval(self, _script, _numkeys, key, token):
        if self.store.get(key) == token:
            del self.store[key]
            return 1
        return 0


@pytest.mark.asyncio
async def test_redis_run_lock_uses_set_nx_and_compare_and_delete():
    redis = _FakeRedis()
    jobs_settings.set_arq_pool_for_tests(redis)
    cid = uuid4()

    token = await acquire_synthesis_run_lock(cid)
    assert token
    call = redis.set_calls[0]
    assert call["key"] == f"mindq:synthesis_run:{cid}"
    assert call["nx"] is True
    assert call["ex"] > synthesis_deadline_seconds()
    assert await acquire_synthesis_run_lock(cid) is None

    await release_synthesis_run_lock(cid, "stale-token")
    assert f"mindq:synthesis_run:{cid}" in redis.store
    await release_synthesis_run_lock(cid, token)
    assert redis.store == {}


# --- get_or_evaluate: lock, refunds -------------------------------------------------


@pytest.mark.asyncio
async def test_lock_held_returns_generating_without_claiming_or_calling(monkeypatch):
    session = _patch_write_session(monkeypatch, FakeSession())
    kwargs = _scoring_kwargs()
    assert await acquire_synthesis_run_lock(kwargs["candidate"].id)

    def complete(_prompt: str) -> str:
        raise AssertionError("a locked-out run must not call Gemini")

    evaluation, status = await JdScoringService.get_or_evaluate(
        session, complete=complete, **kwargs
    )
    assert (evaluation, status) == (None, "generating")
    assert session.synthesis_claims == 0
    assert session.commits == 0


class _SequencedSession(FakeSession):
    """First cache read misses; the re-read under the lock finds a fresh row."""

    def __init__(self, fresh_row):
        super().__init__(existing=None)
        self._fresh_row = fresh_row
        self.reads = 0

    async def execute(self, stmt):
        if not getattr(stmt, "is_update", False):
            self.reads += 1
            if self.reads >= 2:
                self.existing = self._fresh_row
        return await super().execute(stmt)


@pytest.mark.asyncio
async def test_rereads_cache_after_taking_the_lock(monkeypatch):
    kwargs = _scoring_kwargs()
    fresh = SimpleNamespace(
        jd_hash=synthesis_cache_key(kwargs["package"].description, kwargs["outcomes"]),
        status=EVAL_STATUS_OK,
        payload=VALID_SYNTHESIS,
    )
    session = _patch_write_session(monkeypatch, _SequencedSession(fresh))

    def complete(_prompt: str) -> str:
        raise AssertionError("another run just persisted this digest")

    evaluation, status = await JdScoringService.get_or_evaluate(
        session, complete=complete, **kwargs
    )
    assert status == "cached"
    assert evaluation.strengths == VALID_SYNTHESIS["strengths"]
    assert session.synthesis_claims == 0
    # Lock released: the next run can take it.
    assert await acquire_synthesis_run_lock(kwargs["candidate"].id)


@pytest.mark.asyncio
async def test_successful_run_keeps_its_attempt_and_releases_the_lock(monkeypatch):
    session = _patch_write_session(monkeypatch, FakeSession())
    kwargs = _scoring_kwargs()

    _evaluation, status = await JdScoringService.get_or_evaluate(
        session, complete=lambda _p: json.dumps(VALID_SYNTHESIS), **kwargs
    )
    assert status == "generated"
    assert session.synthesis_claims == 1  # claim only, no refund
    assert await acquire_synthesis_run_lock(kwargs["candidate"].id)


@pytest.mark.asyncio
async def test_returned_but_unusable_completion_still_counts(monkeypatch):
    session = _patch_write_session(monkeypatch, FakeSession())
    kwargs = _scoring_kwargs()

    _evaluation, status = await JdScoringService.get_or_evaluate(
        session, complete=lambda _p: "not json", **kwargs
    )
    assert status == "failed"
    # Gemini answered (twice): the attempt was real, so nothing is refunded.
    assert session.synthesis_claims == 1


@pytest.mark.asyncio
async def test_cancelled_run_refunds_its_claim_releases_lock_and_reraises(monkeypatch):
    session = _patch_write_session(monkeypatch, FakeSession())
    kwargs = _scoring_kwargs()

    def complete(_prompt: str) -> str:
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await JdScoringService.get_or_evaluate(session, complete=complete, **kwargs)
    assert session.synthesis_claims == 2  # claim + refund
    assert await acquire_synthesis_run_lock(kwargs["candidate"].id)


@pytest.mark.asyncio
async def test_cap_reached_does_not_refund(monkeypatch):
    class _CappedSession(FakeSession):
        async def execute(self, stmt):
            if getattr(stmt, "is_update", False):
                self.synthesis_claims += 1
                result = MagicMock()
                result.scalar_one_or_none.return_value = None
                return result
            return await super().execute(stmt)

    session = _patch_write_session(monkeypatch, _CappedSession())
    evaluation, status = await JdScoringService.get_or_evaluate(
        session, complete=lambda _p: "unused", **_scoring_kwargs()
    )
    assert (evaluation, status) == (None, "capped")
    assert session.synthesis_claims == 1  # the refused claim; no refund UPDATE


@pytest.mark.asyncio
async def test_refund_decrements_with_a_floor_of_zero(monkeypatch):
    statements = []

    class _Session(FakeSession):
        async def execute(self, stmt):
            statements.append(stmt)
            return await super().execute(stmt)

    _patch_write_session(monkeypatch, _Session())
    await JdScoringService.refund_synthesis_attempt(uuid4())
    sql = str(statements[0].compile(compile_kwargs={"literal_binds": True})).lower()
    assert "greatest(candidates.synthesis_attempt_count - 1, 0)" in sql


# --- single synthesis owner -----------------------------------------------------------


@pytest.mark.asyncio
async def test_score_ai_grades_then_queues_synthesis_outside_the_inflight_window(monkeypatch):
    cid, aid = uuid4(), uuid4()
    order: list[str] = []

    @asynccontextmanager
    async def _session():
        yield AsyncMock()

    async def _grade(_session, _candidate, _aid):
        assert background.is_ai_job_inflight(cid)
        order.append("grade")

    async def _queue(candidate_id, *, rerun_token):
        # Inline (no Redis) refreshes skip while a job is tracked as in flight.
        assert not background.is_ai_job_inflight(candidate_id)
        order.append(f"queue:{rerun_token}")
        return True

    monkeypatch.setattr(background, "SessionLocal", _session)
    monkeypatch.setattr(
        background.CandidateService, "get_candidate", AsyncMock(return_value=SimpleNamespace(id=cid))
    )
    monkeypatch.setattr(background.CandidateService, "evaluate_technical_if_needed", _grade)
    inline = AsyncMock()
    monkeypatch.setattr(background.CandidateService, "evaluate_jd_if_package_complete", inline)
    monkeypatch.setattr(background, "queue_report_synthesis_if_ready", _queue)

    await background.score_ai_for_candidate(cid, aid)

    assert order == ["grade", f"queue:finalize-{aid}"]
    inline.assert_not_awaited()


def _ready_session(monkeypatch, *, ready: bool):
    @asynccontextmanager
    async def _session():
        yield AsyncMock()

    monkeypatch.setattr(background, "SessionLocal", _session)
    monkeypatch.setattr(
        background.CandidateService, "get_candidate", AsyncMock(return_value=SimpleNamespace(id=uuid4()))
    )
    monkeypatch.setattr(
        background.CandidateService, "is_report_ready", AsyncMock(return_value=ready)
    )


@pytest.mark.asyncio
async def test_queue_synthesis_skips_reports_that_are_not_ready(monkeypatch):
    _ready_session(monkeypatch, ready=False)
    enqueue = AsyncMock()
    monkeypatch.setattr("app.jobs.enqueue.enqueue_refresh_report_synthesis", enqueue)

    assert await background.queue_report_synthesis_if_ready(uuid4()) is False
    enqueue.assert_not_awaited()


@pytest.mark.asyncio
async def test_queue_synthesis_follows_up_when_refresh_job_id_is_deduped(monkeypatch):
    _ready_session(monkeypatch, ready=True)
    jobs_settings.set_arq_pool_for_tests(object())
    enqueue = AsyncMock(return_value=None)  # ARQ dedup on refresh:{cand}
    rerun = AsyncMock()
    monkeypatch.setattr("app.jobs.enqueue.enqueue_refresh_report_synthesis", enqueue)
    monkeypatch.setattr(background, "_queue_refresh_rerun", rerun)
    cid = uuid4()

    assert await background.queue_report_synthesis_if_ready(cid, rerun_token="finalize-x")
    enqueue.assert_awaited_once_with(cid)
    rerun.assert_awaited_once_with(cid, token="finalize-x")


@pytest.mark.asyncio
async def test_queue_synthesis_without_redis_runs_inline_and_needs_no_follow_up(monkeypatch):
    _ready_session(monkeypatch, ready=True)
    enqueue = AsyncMock(return_value=None)  # inline result, not a dedup
    rerun = AsyncMock()
    monkeypatch.setattr("app.jobs.enqueue.enqueue_refresh_report_synthesis", enqueue)
    monkeypatch.setattr(background, "_queue_refresh_rerun", rerun)

    assert await background.queue_report_synthesis_if_ready(uuid4())
    rerun.assert_not_awaited()


# --- worker shares ARQ's Redis --------------------------------------------------------


@pytest.mark.asyncio
async def test_worker_startup_adopts_arq_redis_and_shutdown_unregisters(monkeypatch):
    class _Conn:
        async def execute(self, *_a):
            return None

    @asynccontextmanager
    async def _begin():
        yield _Conn()

    monkeypatch.setattr(worker, "engine", SimpleNamespace(begin=_begin, dispose=AsyncMock()))
    monkeypatch.setattr(worker, "shutdown_gemini_executor", lambda: None)
    redis = object()

    await worker.on_startup({"redis": redis})
    assert jobs_settings.get_arq_pool() is redis
    await worker.on_shutdown({})
    assert jobs_settings.get_arq_pool() is None


# --- admin reset ------------------------------------------------------------------------


def _admin_client(session) -> TestClient:
    application = FastAPI()
    application.include_router(admin_router, prefix="/admin")

    async def _db():
        yield session

    async def _ops():
        return HRUserContext(user_id=uuid4(), corporate_id=uuid4(), role="admin")

    application.dependency_overrides[get_db] = _db
    application.dependency_overrides[get_current_ops_user] = _ops
    return TestClient(application)


def _session_returning(value):
    result = MagicMock()
    result.scalar_one_or_none.return_value = value
    session = AsyncMock()
    session.execute = AsyncMock(return_value=result)
    return session


def test_admin_reset_zeroes_attempts_and_requeues(monkeypatch):
    cid = uuid4()
    session = _session_returning(cid)
    heal = AsyncMock(return_value=True)
    monkeypatch.setattr(admin_ops, "heal_report_synthesis", heal)

    res = _admin_client(session).post(f"/admin/candidates/{cid}/synthesis/reset")

    assert res.status_code == 200
    assert res.json() == {"synthesis_attempt_count": 0, "requeued": True}
    stmt = session.execute.await_args.args[0]
    assert stmt.is_update
    assert "synthesis_attempt_count" in str(stmt)
    session.commit.assert_awaited_once()
    heal.assert_awaited_once_with(cid)


def test_admin_reset_unknown_candidate_is_404(monkeypatch):
    session = _session_returning(None)
    heal = AsyncMock()
    monkeypatch.setattr(admin_ops, "heal_report_synthesis", heal)

    res = _admin_client(session).post(f"/admin/candidates/{uuid4()}/synthesis/reset")

    assert res.status_code == 404
    session.commit.assert_not_awaited()
    heal.assert_not_awaited()
