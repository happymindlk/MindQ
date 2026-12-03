"""OTP email delivery runs after the response; gates and commits run before it."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.services import admin_otp, candidate_otp, email, hr_otp, otp_delivery
from app.services.candidate_otp import CandidateOtpError, request_candidate_otp
from app.services.otp_delivery import deliver_otp_in_background


class _Result:
    def __init__(self, items=()):
        self._items = list(items)

    def scalars(self):
        return self

    def all(self):
        return self._items


class _Db:
    """Records commits and statements; returns ``rows`` once a commit happened."""

    def __init__(self, rows=()):
        self.events: list[str] = []
        self.added = []
        self._rows = list(rows)

    async def execute(self, stmt, *_a, **_k):
        self.events.append(f"execute:{str(stmt).split()[0]}")
        return _Result(self._rows if "commit" in self.events else ())

    def add(self, row):
        self.added.append(row)

    async def commit(self):
        self.events.append("commit")

    async def rollback(self):
        self.events.append("rollback")


class _Scheduler:
    """Stand-in for ``BackgroundTasks.add_task``: queue now, run later."""

    def __init__(self):
        self.calls = []

    def __call__(self, func, *args, **kwargs):
        self.calls.append((func, args, kwargs))

    async def run(self):
        for func, args, kwargs in self.calls:
            await func(*args, **kwargs)


def _use_db(module, monkeypatch, db):
    async def _run(fn, *args):
        return await fn(db, *args)

    monkeypatch.setattr(module, "run_with_session", _run)


# ---------------------------------------------------------------------------
# deliver_otp_in_background
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delivery_success_runs_finalize_only():
    on_success, on_failure = AsyncMock(), AsyncMock()
    ok = await deliver_otp_in_background(
        portal="candidate", send=AsyncMock(), on_success=on_success, on_failure=on_failure
    )
    assert ok is True
    on_success.assert_awaited_once()
    on_failure.assert_not_awaited()


@pytest.mark.asyncio
async def test_delivery_failure_runs_discard_and_never_raises():
    on_success = AsyncMock()
    on_failure = AsyncMock(side_effect=RuntimeError("db down"))
    ok = await deliver_otp_in_background(
        portal="hr",
        send=AsyncMock(side_effect=RuntimeError("SES throttled")),
        on_success=on_success,
        on_failure=on_failure,
    )
    assert ok is False
    on_failure.assert_awaited_once()
    on_success.assert_not_awaited()


@pytest.mark.asyncio
async def test_delivery_deadline_counts_as_failure():
    async def _hang():
        await asyncio.sleep(5)

    on_success, on_failure = AsyncMock(), AsyncMock()
    ok = await deliver_otp_in_background(
        portal="admin",
        send=_hang,
        on_success=on_success,
        on_failure=on_failure,
        deadline_s=0.01,
    )
    assert ok is False
    on_failure.assert_awaited_once()
    on_success.assert_not_awaited()


# ---------------------------------------------------------------------------
# Candidate service
# ---------------------------------------------------------------------------


@pytest.fixture
def _candidate_gates(monkeypatch):
    monkeypatch.setattr(candidate_otp, "_validate_login_target", AsyncMock())
    monkeypatch.setattr(
        candidate_otp, "_find_existing_login_candidate", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(candidate_otp, "_is_locked", AsyncMock(return_value=False))
    monkeypatch.setattr(candidate_otp, "_recent_sends", AsyncMock(return_value=[]))
    monkeypatch.setattr(candidate_otp, "ses_configured", lambda: True)


@pytest.mark.asyncio
async def test_candidate_responds_before_sending(monkeypatch, _candidate_gates):
    old = SimpleNamespace(locked_until=None, consumed_at=None, otp_hash="h")
    db = _Db(rows=[old])
    _use_db(candidate_otp, monkeypatch, db)
    send = AsyncMock()
    monkeypatch.setattr(candidate_otp, "send_candidate_otp_email", send)
    scheduler = _Scheduler()

    res = await request_candidate_otp(
        db, "HM-ABC", "Ada@Example.com", schedule=scheduler
    )

    assert res.status == "otp_required" and res.temp_token
    assert db.events[-1] == "commit"  # challenge committed before responding
    send.assert_not_awaited()  # email not sent on the request path
    assert old.consumed_at is None  # older code stays valid until delivery
    assert scheduler.calls[0][0] is deliver_otp_in_background

    await scheduler.run()
    send.assert_awaited_once()
    assert send.await_args.args[0] == "ada@example.com"
    assert old.consumed_at is not None and old.otp_hash == ""


@pytest.mark.asyncio
async def test_candidate_background_failure_discards(monkeypatch, _candidate_gates):
    db = _Db()
    _use_db(candidate_otp, monkeypatch, db)
    monkeypatch.setattr(
        candidate_otp,
        "send_candidate_otp_email",
        AsyncMock(side_effect=RuntimeError("SES throttled")),
    )
    scheduler = _Scheduler()
    await request_candidate_otp(db, "HM-ABC", "ada@example.com", schedule=scheduler)
    db.events.clear()
    await scheduler.run()
    assert db.events == ["execute:DELETE", "commit"]


@pytest.mark.asyncio
async def test_candidate_unconfigured_mailer_fails_before_commit(
    monkeypatch, _candidate_gates
):
    monkeypatch.setattr(candidate_otp, "ses_configured", lambda: False)
    db = _Db()
    scheduler = _Scheduler()
    with pytest.raises(CandidateOtpError) as exc:
        await request_candidate_otp(db, "HM-ABC", "ada@example.com", schedule=scheduler)
    assert exc.value.status_code == 503
    assert "commit" not in db.events and not db.added
    assert scheduler.calls == []


@pytest.mark.asyncio
async def test_candidate_cooldown_carries_retry_after(monkeypatch, _candidate_gates):
    recent = datetime.now(timezone.utc) - timedelta(seconds=10)
    monkeypatch.setattr(candidate_otp, "_recent_sends", AsyncMock(return_value=[recent]))
    with pytest.raises(CandidateOtpError) as exc:
        await request_candidate_otp(_Db(), "HM-ABC", "ada@example.com")
    assert exc.value.status_code == 429
    assert 45 <= exc.value.retry_after <= 50


# ---------------------------------------------------------------------------
# HR service
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hr_responds_before_sending(monkeypatch):
    membership = SimpleNamespace(user_id=uuid4())
    monkeypatch.setattr(
        hr_otp, "_resolve_membership", AsyncMock(return_value=(membership, None))
    )
    monkeypatch.setattr(hr_otp, "_is_locked", AsyncMock(return_value=False))
    monkeypatch.setattr(hr_otp, "_recent_sends", AsyncMock(return_value=[]))
    monkeypatch.setattr(hr_otp, "ses_configured", lambda: True)
    send = AsyncMock(side_effect=RuntimeError("SES down"))
    monkeypatch.setattr(hr_otp, "send_hr_otp_email", send)
    db = _Db()
    _use_db(hr_otp, monkeypatch, db)
    scheduler = _Scheduler()

    res = await hr_otp.request_hr_otp(db, "hr@acme.test", schedule=scheduler)
    assert res.status == "otp_required"
    send.assert_not_awaited()

    db.events.clear()
    await scheduler.run()
    assert db.events == ["execute:DELETE", "commit"]


# ---------------------------------------------------------------------------
# Admin service
# ---------------------------------------------------------------------------


@pytest.fixture
def _admin_gates(monkeypatch):
    session = SimpleNamespace(
        user_id=uuid4(),
        email="ops@mindq.test",
        access_token="new-access",
        refresh_token="new-refresh",
        expires_in=3600,
    )
    monkeypatch.setattr(
        admin_otp, "verify_supabase_password", AsyncMock(return_value=session)
    )
    monkeypatch.setattr(
        admin_otp, "_ops_membership", AsyncMock(return_value=SimpleNamespace())
    )
    monkeypatch.setattr(admin_otp, "_retire_expired", AsyncMock())
    monkeypatch.setattr(admin_otp, "_is_locked", AsyncMock(return_value=False))
    monkeypatch.setattr(admin_otp, "_recent_sends", AsyncMock(return_value=[]))
    monkeypatch.setattr(admin_otp, "ses_configured", lambda: True)
    revoke = AsyncMock()
    monkeypatch.setattr(admin_otp, "revoke_supabase_session", revoke)
    return session, revoke


@pytest.mark.asyncio
async def test_admin_commits_before_send_and_revokes_on_failure(monkeypatch, _admin_gates):
    _session, revoke = _admin_gates
    send = AsyncMock(side_effect=RuntimeError("SES down"))
    monkeypatch.setattr(admin_otp, "send_admin_otp_email", send)
    db = _Db()
    _use_db(admin_otp, monkeypatch, db)
    scheduler = _Scheduler()

    res = await admin_otp.start_admin_login(
        db, "ops@mindq.test", "pw", schedule=scheduler
    )
    assert res.status == "otp_required"
    assert db.events[-1] == "commit"
    send.assert_not_awaited()
    revoke.assert_not_awaited()

    db.events.clear()
    await scheduler.run()
    assert db.events == ["execute:DELETE", "commit"]
    revoke.assert_awaited_once_with("new-access")


@pytest.mark.asyncio
async def test_admin_success_burns_old_codes_after_delivery(monkeypatch, _admin_gates):
    _session, revoke = _admin_gates
    old = SimpleNamespace(
        locked_until=None,
        consumed_at=None,
        otp_hash="h",
        access_token=admin_otp.seal_secret("old-access"),
        refresh_token=admin_otp.seal_secret("old-refresh"),
    )
    db = _Db(rows=[old])
    _use_db(admin_otp, monkeypatch, db)
    monkeypatch.setattr(admin_otp, "send_admin_otp_email", AsyncMock())
    scheduler = _Scheduler()

    await admin_otp.start_admin_login(db, "ops@mindq.test", "pw", schedule=scheduler)
    assert old.consumed_at is None
    await scheduler.run()
    assert old.consumed_at is not None and old.access_token is None
    revoke.assert_awaited_once_with("old-access")


@pytest.mark.asyncio
async def test_admin_inline_failure_is_503(monkeypatch, _admin_gates):
    _session, revoke = _admin_gates
    monkeypatch.setattr(
        admin_otp, "send_admin_otp_email", AsyncMock(side_effect=RuntimeError("down"))
    )
    db = _Db()
    with pytest.raises(admin_otp.AdminLoginError) as exc:
        await admin_otp.start_admin_login(db, "ops@mindq.test", "pw")
    assert exc.value.status_code == 503
    assert "execute:DELETE" in db.events
    revoke.assert_awaited_once_with("new-access")


# ---------------------------------------------------------------------------
# SES client
# ---------------------------------------------------------------------------


def test_ses_client_is_built_once(monkeypatch):
    import boto3

    monkeypatch.setattr(email.settings, "AWS_REGION", "ap-south-1")
    monkeypatch.setattr(email.settings, "AWS_ACCESS_KEY_ID", "AKIA_TEST")
    monkeypatch.setattr(email.settings, "AWS_SECRET_ACCESS_KEY", "secret")
    factory = MagicMock(side_effect=lambda *a, **k: object())
    monkeypatch.setattr(boto3, "client", factory)
    email.reset_ses_client_cache()
    try:
        assert email._ses_client() is email._ses_client()
        assert factory.call_count == 1
    finally:
        email.reset_ses_client_cache()


def test_otp_delivery_deadline_exceeds_ses_worst_case():
    cfg = email.SES_CLIENT_CONFIG
    attempts = cfg.retries["max_attempts"]
    worst = attempts * (cfg.connect_timeout + cfg.read_timeout)
    assert otp_delivery.OTP_DELIVERY_DEADLINE_S >= worst
