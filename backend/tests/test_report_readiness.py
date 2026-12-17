"""Report readiness (generating | ready | failed), stall detection and Retry."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import candidate_reports as candidate_reports_module
from app.api.v1 import client as client_module
from app.auth import ClientUserContext, HRUserContext, get_current_client_user, get_current_hr_user
from app.database import get_db
from app.security import RateLimiter
from app.services import jd_scoring, report_readiness
from app.services.report_readiness import (
    REPORT_STALL_AFTER,
    ReadinessInput,
    ReportRetryError,
    claim_synthesis_lock,
    dashboard_report_state,
    dashboard_report_status,
    heal_report_synthesis,
    load_dashboard_report_statuses,
    load_report_retry_marks,
    mark_report_retry,
    request_report_retry,
    synthesis_lock_ttl_seconds,
)

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _clean_marks():
    report_readiness.reset_report_retry_marks()
    yield
    report_readiness.reset_report_retry_marks()


def _status(**overrides):
    kwargs = dict(
        report_available=True,
        has_job_description=True,
        eval_status=None,
        eval_generated_at=None,
        last_completed_at=NOW - timedelta(minutes=1),
        synthesis_capped=False,
        now=NOW,
    )
    kwargs.update(overrides)
    return dashboard_report_status(**kwargs)


# --- pure rule -----------------------------------------------------------------


def test_no_report_available_has_no_status():
    assert _status(report_available=False) is None


def test_package_without_role_brief_is_ready_immediately():
    assert _status(has_job_description=False) == "ready"


@pytest.mark.parametrize("eval_status", ["ok", "held_for_review"])
def test_fresh_synthesis_is_ready(eval_status):
    assert _status(eval_status=eval_status, eval_generated_at=NOW) == "ready"


def test_synthesis_older_than_last_completion_is_still_generating():
    assert (
        _status(eval_status="ok", eval_generated_at=NOW - timedelta(minutes=5))
        == "generating"
    )


def test_missing_synthesis_shortly_after_completion_is_generating():
    assert _status() == "generating"


def _state(**overrides):
    kwargs = dict(
        report_available=True,
        has_job_description=True,
        eval_status=None,
        eval_generated_at=None,
        last_completed_at=NOW - timedelta(minutes=1),
        synthesis_capped=False,
        now=NOW,
    )
    kwargs.update(overrides)
    return dashboard_report_state(**kwargs)


def test_fresh_failed_synthesis_heals_instead_of_failing():
    assert _state(eval_status="failed", eval_generated_at=NOW) == ("generating", True)


def test_generating_row_shortly_after_completion_needs_no_heal():
    assert _state() == ("generating", False)


def test_retry_after_failure_shows_generating_until_new_result():
    assert (
        _status(
            eval_status="failed",
            eval_generated_at=NOW - timedelta(minutes=2),
            retry_requested_at=NOW - timedelta(seconds=10),
        )
        == "generating"
    )


def test_capped_synthesis_is_the_only_failed_state():
    assert _state(synthesis_capped=True) == ("failed", False)
    assert _state(
        synthesis_capped=True, eval_status="failed", eval_generated_at=NOW
    ) == ("failed", False)


def test_stalled_synthesis_heals_and_stays_generating():
    stale = NOW - REPORT_STALL_AFTER - timedelta(seconds=1)
    assert _state(last_completed_at=stale) == ("generating", True)


def test_retry_restarts_the_stall_clock():
    stale = NOW - REPORT_STALL_AFTER - timedelta(minutes=5)
    assert _state(
        last_completed_at=stale, retry_requested_at=NOW - timedelta(minutes=1)
    ) == ("generating", False)


def test_incomplete_report_stall_counts_from_the_deadline():
    long_ago = NOW - timedelta(days=3)
    assert _state(
        last_completed_at=long_ago, close_time=NOW - timedelta(minutes=2)
    ) == ("generating", False)
    assert _state(
        last_completed_at=long_ago, close_time=NOW - timedelta(hours=1)
    ) == ("generating", True)


# --- retry markers ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_retry_marks_fall_back_to_process_memory_and_expire():
    cid = uuid4()
    await mark_report_retry(cid, now=1_000.0)
    marks = await load_report_retry_marks([cid], now=1_010.0)
    assert marks[cid] == datetime.fromtimestamp(1_000.0, tz=timezone.utc)
    expired = await load_report_retry_marks(
        [cid], now=1_000.0 + report_readiness.REPORT_RETRY_MARK_TTL_SECONDS + 1
    )
    assert expired == {}


@pytest.mark.asyncio
async def test_retry_marks_use_redis_when_available(monkeypatch):
    cid = uuid4()
    pool = MagicMock()
    pool.set = AsyncMock()
    pool.mget = AsyncMock(return_value=[b"1700000000.0"])
    monkeypatch.setattr(report_readiness, "get_arq_pool", lambda: pool)
    await mark_report_retry(cid, now=1_700_000_000.0)
    pool.set.assert_awaited_once()
    assert pool.set.await_args.kwargs["ex"] == report_readiness.REPORT_RETRY_MARK_TTL_SECONDS
    marks = await load_report_retry_marks([cid], now=1_700_000_010.0)
    assert marks[cid].timestamp() == 1_700_000_000.0


# --- in-flight lock / self-healing --------------------------------------------------


@pytest.mark.asyncio
async def test_synthesis_lock_memory_fallback_blocks_duplicates_until_ttl():
    cid = uuid4()
    ttl = synthesis_lock_ttl_seconds()
    assert ttl >= 45
    assert await claim_synthesis_lock(cid, now=100.0) is True
    assert await claim_synthesis_lock(cid, now=100.0 + ttl - 1) is False
    assert await claim_synthesis_lock(cid, now=100.0 + ttl) is True


@pytest.mark.asyncio
async def test_synthesis_lock_uses_redis_set_nx_with_run_lock_ttl(monkeypatch):
    cid = uuid4()
    pool = MagicMock()
    pool.set = AsyncMock(side_effect=[True, None])
    monkeypatch.setattr(report_readiness, "get_arq_pool", lambda: pool)
    assert await claim_synthesis_lock(cid) is True
    assert await claim_synthesis_lock(cid) is False
    kwargs = pool.set.await_args.kwargs
    assert kwargs == {"ex": synthesis_lock_ttl_seconds(), "nx": True}
    # Outlives a whole synthesis run (deadline + grace), not the old 45s.
    assert synthesis_lock_ttl_seconds() == jd_scoring.synthesis_run_lock_ttl_seconds()
    assert synthesis_lock_ttl_seconds() > 45


@pytest.mark.asyncio
async def test_synthesis_lock_refused_while_job_runs_in_process(monkeypatch):
    monkeypatch.setattr("app.services.background.is_ai_job_inflight", lambda _cid: True)
    assert await claim_synthesis_lock(uuid4()) is False


@pytest.mark.asyncio
async def test_heal_queues_once_per_lock_window_and_marks_retry():
    cid = uuid4()
    enqueue = AsyncMock()
    assert await heal_report_synthesis(cid, enqueue) is True
    assert await heal_report_synthesis(cid, enqueue) is False
    enqueue.assert_awaited_once_with(cid)
    assert cid in await load_report_retry_marks([cid])


@pytest.mark.asyncio
async def test_heal_never_raises_when_enqueue_fails():
    enqueue = AsyncMock(side_effect=RuntimeError("redis down"))
    assert await heal_report_synthesis(uuid4(), enqueue) is False


# --- batched loader ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_loader_heals_failed_rows_and_reports_generating(monkeypatch):
    pkg = SimpleNamespace(description="", target_role="Analyst", title="Suite", close_time=None)
    failed_c = SimpleNamespace(id=uuid4(), synthesis_attempt_count=1)
    capped_c = SimpleNamespace(id=uuid4(), synthesis_attempt_count=99)
    session = AsyncMock()
    session.execute = AsyncMock(
        return_value=_rows([(failed_c.id, "failed", NOW), (capped_c.id, "failed", NOW)])
    )
    healed: list = []

    async def _heal(cid, *_a, **_k):
        healed.append(cid)
        return True

    monkeypatch.setattr(report_readiness, "heal_report_synthesis", _heal)

    out = await load_dashboard_report_statuses(
        session,
        [ReadinessInput(failed_c, pkg, True), ReadinessInput(capped_c, pkg, True)],
        last_completed={failed_c.id: NOW - timedelta(minutes=1), capped_c.id: NOW - timedelta(minutes=1)},
        now=NOW,
    )

    assert out == {failed_c.id: "generating", capped_c.id: "failed"}
    assert healed == [failed_c.id]


def _rows(rows):
    res = MagicMock()
    res.all.return_value = rows
    return res


@pytest.mark.asyncio
async def test_loader_queries_only_eligible_candidates_once():
    pkg = SimpleNamespace(description="", target_role="Analyst", title="Suite", close_time=None)
    ready_c = SimpleNamespace(id=uuid4(), synthesis_attempt_count=0)
    pending_c = SimpleNamespace(id=uuid4(), synthesis_attempt_count=0)
    ineligible = SimpleNamespace(id=uuid4(), synthesis_attempt_count=0)
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_rows([(ready_c.id, "ok", NOW)]))

    out = await load_dashboard_report_statuses(
        session,
        [
            ReadinessInput(ready_c, pkg, True),
            ReadinessInput(pending_c, pkg, True),
            ReadinessInput(ineligible, pkg, False),
        ],
        last_completed={ready_c.id: NOW - timedelta(minutes=1), pending_c.id: NOW},
        now=NOW,
    )

    assert out == {ready_c.id: "ready", pending_c.id: "generating", ineligible.id: None}
    session.execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_loader_skips_queries_when_nothing_is_eligible():
    session = AsyncMock()
    cand = SimpleNamespace(id=uuid4())
    out = await load_dashboard_report_statuses(session, [ReadinessInput(cand, None, False)])
    assert out == {cand.id: None}
    session.execute.assert_not_awaited()


# --- request_report_retry ---------------------------------------------------------


def _count_session(count: int) -> AsyncMock:
    res = MagicMock()
    res.scalar_one.return_value = count
    session = AsyncMock()
    session.execute = AsyncMock(return_value=res)
    return session


@pytest.mark.asyncio
async def test_retry_queues_once_and_dedupes_inside_lock_window(monkeypatch):
    enqueue = AsyncMock()
    monkeypatch.setattr("app.jobs.enqueue.enqueue_refresh_report_synthesis", enqueue)
    candidate = SimpleNamespace(id=uuid4(), synthesis_attempt_count=1)

    assert await request_report_retry(_count_session(2), candidate) == "generating"
    assert await request_report_retry(_count_session(2), candidate) == "generating"

    enqueue.assert_awaited_once_with(candidate.id, await_inline=False)
    assert candidate.id in await load_report_retry_marks([candidate.id])


@pytest.mark.asyncio
async def test_retry_refuses_when_synthesis_cap_reached():
    candidate = SimpleNamespace(id=uuid4(), synthesis_attempt_count=99)
    with pytest.raises(ReportRetryError) as exc:
        await request_report_retry(_count_session(2), candidate)
    assert exc.value.code == "SYNTHESIS_CAP"


@pytest.mark.asyncio
async def test_retry_refuses_without_a_finalized_module():
    candidate = SimpleNamespace(id=uuid4(), synthesis_attempt_count=0)
    with pytest.raises(ReportRetryError) as exc:
        await request_report_retry(_count_session(0), candidate)
    assert exc.value.code == "REPORT_NOT_AVAILABLE"


# --- HTTP routes --------------------------------------------------------------------


def _scalar(value):
    res = MagicMock()
    res.scalar_one_or_none.return_value = value
    return res


def _client_app(corporate_id, db):
    application = FastAPI()
    application.include_router(client_module.router, prefix="/api/v1/client")

    async def _db():
        yield db

    async def _user():
        return ClientUserContext(user_id=uuid4(), corporate_id=corporate_id, email="hr@a.test")

    application.dependency_overrides[get_db] = _db
    application.dependency_overrides[get_current_client_user] = _user
    return TestClient(application)


def _hr_app(corporate_id, db, role="hr"):
    application = FastAPI()
    application.include_router(candidate_reports_module.router, prefix="/api/v1/candidates")

    async def _db():
        yield db

    async def _hr():
        return HRUserContext(user_id=uuid4(), corporate_id=corporate_id, email="hr@a.test", role=role)

    application.dependency_overrides[get_db] = _db
    application.dependency_overrides[get_current_hr_user] = _hr
    return TestClient(application)


@pytest.fixture(autouse=True)
def _fresh_limiters(monkeypatch):
    monkeypatch.setattr(client_module, "report_view_limiter", RateLimiter(50, 600))
    monkeypatch.setattr(candidate_reports_module, "report_view_limiter", RateLimiter(50, 600))


def test_client_retry_returns_generating(monkeypatch):
    corp = uuid4()
    candidate = SimpleNamespace(id=uuid4(), corporate_id=corp, synthesis_attempt_count=0)
    retry = AsyncMock(return_value="generating")
    monkeypatch.setattr(client_module, "request_report_retry", retry)
    db = AsyncMock()
    db.execute = AsyncMock(return_value=_scalar(candidate))

    res = _client_app(corp, db).post(f"/api/v1/client/candidates/{candidate.id}/report/retry")

    assert res.status_code == 200
    assert res.json() == {"report_status": "generating"}
    retry.assert_awaited_once()


def test_client_retry_cross_tenant_is_404(monkeypatch):
    retry = AsyncMock()
    monkeypatch.setattr(client_module, "request_report_retry", retry)
    db = AsyncMock()
    db.execute = AsyncMock(return_value=_scalar(None))

    res = _client_app(uuid4(), db).post(f"/api/v1/client/candidates/{uuid4()}/report/retry")

    assert res.status_code == 404
    retry.assert_not_awaited()


def test_client_retry_cap_maps_to_409(monkeypatch):
    corp = uuid4()
    candidate = SimpleNamespace(id=uuid4(), corporate_id=corp, synthesis_attempt_count=99)
    db = AsyncMock()
    db.execute = AsyncMock(return_value=_scalar(candidate))

    res = _client_app(corp, db).post(f"/api/v1/client/candidates/{candidate.id}/report/retry")

    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "SYNTHESIS_CAP"


def test_hr_retry_other_tenant_is_forbidden(monkeypatch):
    retry = AsyncMock()
    monkeypatch.setattr(candidate_reports_module, "request_report_retry", retry)
    candidate = SimpleNamespace(id=uuid4(), corporate_id=uuid4(), synthesis_attempt_count=0)
    db = AsyncMock()
    db.execute = AsyncMock(return_value=_scalar(candidate))

    res = _hr_app(uuid4(), db).post(f"/api/v1/candidates/{candidate.id}/report/retry")

    assert res.status_code == 403
    retry.assert_not_awaited()


def test_hr_retry_same_tenant_queues(monkeypatch):
    corp = uuid4()
    retry = AsyncMock(return_value="generating")
    monkeypatch.setattr(candidate_reports_module, "request_report_retry", retry)
    candidate = SimpleNamespace(id=uuid4(), corporate_id=corp, synthesis_attempt_count=0)
    db = AsyncMock()
    db.execute = AsyncMock(return_value=_scalar(candidate))

    res = _hr_app(corp, db).post(f"/api/v1/candidates/{candidate.id}/report/retry")

    assert res.status_code == 200
    assert res.json() == {"report_status": "generating"}
