"""Single-device session lock + portal session lifecycle for candidate login."""
from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import jwt
import pytest

from app.auth import get_current_candidate, issue_candidate_token
from app.database import get_db
from app.main import app
from app.models.candidate_session import (
    REASON_ADMIN_RESET,
    REASON_NEW_LOGIN,
    REASON_USER_LOGOUT,
    SESSION_ACTIVE,
    SESSION_LOGGED_OUT,
    SESSION_REVOKED,
    SESSION_SUPERSEDED,
)
from app.security import (
    candidate_otp_limiter,
    candidate_otp_verify_limiter,
    login_limiter,
)
from app.services.candidate_session_lock import (
    ACTIVE_SESSION_WINDOW,
    DEVICE_SESSION_CONFLICT_DETAIL,
    clear_device_session,
    enforce_device_login,
    is_active_session,
)
from app.services.candidate_sessions import (
    CONCURRENT_SESSION_DETAIL,
    SESSION_INACTIVITY_MINUTES,
)
from app.services.session_log import CONCURRENT_LOGIN_BLOCKED, LOGIN, LOGOUT
from tests.session_fakes import install_fake_sessions

SEND_URL = "/api/v1/candidates/auth/otp/send"
LOGIN_URL = "/api/v1/candidates/auth/otp/verify"
LOGOUT_URL = "/api/v1/candidate/logout"
DASHBOARD_URL = "/api/v1/candidate/dashboard"
SEND_PAYLOAD = {
    "first_name": "Ada",
    "full_name": "Ada Lovelace",
    "email": "ada@example.com",
    "access_code": "HM-ABCDEF-1",
    "terms_accepted": True,
}
PAYLOAD = {
    "first_name": "Ada",
    "full_name": "Ada Lovelace",
    "email": "ada@example.com",
    "access_code": "HM-ABCDEF-1",
    "temp_token": "t" * 24,
    "otp_code": "123456",
    "terms_accepted": True,
}
CHROME_WIN = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
SAFARI_IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
)
MAC_SAFARI = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.5 Safari/605.1.15"
)
MAC_CHROME = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
# iPadOS Safari "Request Desktop Website" (default on iPad) is identical to Mac Safari.
IPAD_DESKTOP_SAFARI = MAC_SAFARI
IPAD_DESKTOP_CHROME = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1"
)
IPAD_CLASSIC = (
    "Mozilla/5.0 (iPad; CPU OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
)
ANDROID_CHROME = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
)
#: Longer than the old 3-minute window, well inside the 90-minute inactivity limit.
SHORT_IDLE = timedelta(minutes=10)


class _FakeSession:
    def __init__(self) -> None:
        self.added: list[object] = []
        self.commits = 0

    def add(self, row: object) -> None:
        self.added.append(row)

    async def commit(self) -> None:
        self.commits += 1

    async def refresh(self, row: object) -> None:
        return None

    async def execute(self, *_a, **_k):
        return SimpleNamespace(first=lambda: None, scalar_one_or_none=lambda: None)


def _candidate(
    *,
    active_device_id: str | None = None,
    session_last_seen_at: datetime | None = None,
) -> SimpleNamespace:
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id=uuid4(),
        corporate_id=uuid4(),
        package_id=uuid4(),
        first_name="Ada",
        full_name="Ada Lovelace",
        email="ada@example.com",
        access_code="HM-ABCDEF-1",
        logged_in_at=now,
        terms_accepted_at=now,
        active_device_id=active_device_id,
        session_last_seen_at=session_last_seen_at,
        created_at=now,
        token=None,
    )


# --- legacy soft-lock helpers (still used at OTP send) ----------------------


def test_is_active_session_respects_three_minute_window():
    now = datetime.now(timezone.utc)
    active = _candidate(
        active_device_id="device-a",
        session_last_seen_at=now - timedelta(minutes=2, seconds=50),
    )
    expired = _candidate(
        active_device_id="device-a",
        session_last_seen_at=now - ACTIVE_SESSION_WINDOW - timedelta(seconds=1),
    )
    assert is_active_session(active, now=now) is True
    assert is_active_session(expired, now=now) is False


def test_enforce_blocks_other_device_inside_window():
    now = datetime.now(timezone.utc)
    candidate = _candidate(active_device_id="device-a", session_last_seen_at=now)
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        enforce_device_login(candidate, "device-b")
    assert exc.value.status_code == 409
    assert exc.value.detail == DEVICE_SESSION_CONFLICT_DETAIL


def test_enforce_allows_same_device_and_expired_lock():
    now = datetime.now(timezone.utc)
    same = _candidate(active_device_id="device-a", session_last_seen_at=now)
    enforce_device_login(same, "device-a")

    expired = _candidate(
        active_device_id="device-a",
        session_last_seen_at=now - ACTIVE_SESSION_WINDOW - timedelta(seconds=5),
    )
    enforce_device_login(expired, "device-b")


def test_clear_device_session_releases_lock():
    candidate = _candidate(
        active_device_id="device-a",
        session_last_seen_at=datetime.now(timezone.utc),
    )
    clear_device_session(candidate)
    assert candidate.active_device_id is None
    enforce_device_login(candidate, "device-b")


# --- endpoint flows ---------------------------------------------------------


@pytest.fixture
def _otp_login_env(monkeypatch):
    for limiter in (login_limiter, candidate_otp_limiter, candidate_otp_verify_limiter):
        limiter.reset()
        monkeypatch.setattr(limiter, "max_requests", 100)

    state = {
        "candidate": _candidate(),
        "session": _FakeSession(),
        "sessions": install_fake_sessions(monkeypatch),
    }

    async def _fake_db() -> AsyncIterator[_FakeSession]:
        yield state["session"]

    async def fake_verify(_db, **_kwargs):
        return None

    async def fake_login(_db, data):
        cand = state["candidate"]
        cand.first_name = data.first_name
        cand.full_name = data.full_name
        cand.email = str(data.email)
        cand.access_code = data.access_code
        return cand, False

    async def fake_get_candidate(_db, candidate_id):
        cand = state["candidate"]
        return cand if cand.id == candidate_id else None

    async def fake_dashboard(_db, _cand):
        return {"ok": True}

    app.dependency_overrides[get_db] = _fake_db
    monkeypatch.setattr("app.api.v1.candidate_auth.verify_candidate_challenge", fake_verify)
    monkeypatch.setattr("app.api.v1.candidate_auth.CandidateService.login", fake_login)
    monkeypatch.setattr("app.auth.CandidateService.get_candidate", fake_get_candidate)
    monkeypatch.setattr("app.api.v1.candidate.CandidateService.get_dashboard", fake_dashboard)
    yield state
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_current_candidate, None)
    for limiter in (login_limiter, candidate_otp_limiter, candidate_otp_verify_limiter):
        limiter.reset()


async def _login(client, device: str, ua: str = CHROME_WIN):
    return await client.post(
        LOGIN_URL, json=PAYLOAD, headers={"X-Device-Id": device, "User-Agent": ua}
    )


def _sid(token: str) -> UUID:
    return UUID(jwt.decode(token, options={"verify_signature": False})["sid"])


def _auth(token: str, device: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "X-Device-Id": device}


def _events(rows, event_type):
    return [r for r in rows if getattr(r, "event_type", None) == event_type]


@pytest.mark.asyncio
async def test_otp_send_returns_409_without_email_when_other_device_active(
    async_client, _otp_login_env, monkeypatch
):
    """Step 1 must reject before SES when another device holds the soft lock."""
    state = _otp_login_env
    now = datetime.now(timezone.utc)
    state["candidate"].active_device_id = "device-a"
    state["candidate"].session_last_seen_at = now

    email_calls: list[tuple[str, str]] = []

    async def fake_validate(_db, _access_code, _email):
        return None

    async def fake_find(_db, _access_code, _email):
        return state["candidate"]

    async def fake_send_email(to_email: str, otp: str) -> None:
        email_calls.append((to_email, otp))

    monkeypatch.setattr("app.services.candidate_otp._validate_login_target", fake_validate)
    monkeypatch.setattr("app.services.candidate_otp._find_existing_login_candidate", fake_find)
    monkeypatch.setattr("app.services.candidate_otp.send_candidate_otp_email", fake_send_email)

    blocked = await async_client.post(SEND_URL, json=SEND_PAYLOAD, headers={"X-Device-Id": "device-b"})
    assert blocked.status_code == 409
    assert blocked.json()["detail"] == DEVICE_SESSION_CONFLICT_DETAIL
    assert email_calls == []
    assert state["session"].added == []
    assert state["session"].commits == 0


@pytest.mark.asyncio
async def test_otp_send_returns_409_when_assessment_live_on_other_device(
    async_client, _otp_login_env, monkeypatch
):
    """R1 pre-check: no code is emailed while an assessment is live elsewhere."""
    state = _otp_login_env
    first = await _login(async_client, "device-a")
    state["sessions"].age(_sid(first.json()["token"]), timedelta(minutes=20))
    state["candidate"].session_last_seen_at = datetime.now(timezone.utc) - timedelta(minutes=20)
    state["sessions"].live_assessment = True

    email_calls: list[str] = []

    async def fake_validate(_db, _access_code, _email):
        return None

    async def fake_find(_db, _access_code, _email):
        return state["candidate"]

    async def fake_send_email(to_email: str, otp: str) -> None:
        email_calls.append(to_email)

    monkeypatch.setattr("app.services.candidate_otp._validate_login_target", fake_validate)
    monkeypatch.setattr("app.services.candidate_otp._find_existing_login_candidate", fake_find)
    monkeypatch.setattr("app.services.candidate_otp.send_candidate_otp_email", fake_send_email)

    res = await async_client.post(SEND_URL, json=SEND_PAYLOAD, headers={"X-Device-Id": "device-b"})
    assert res.status_code == 409
    assert res.json()["detail"] == CONCURRENT_SESSION_DETAIL
    assert email_calls == []


@pytest.mark.asyncio
async def test_login_opens_session_with_parsed_device(async_client, _otp_login_env):
    state = _otp_login_env
    res = await _login(async_client, "device-a")
    assert res.status_code == 200
    sid = _sid(res.json()["token"])
    row = state["sessions"].rows[sid]
    assert row.session_status == SESSION_ACTIVE
    assert row.device_id == "device-a"
    assert (row.device_type, row.os_name, row.browser_name) == ("desktop", "Windows", "Chrome")
    assert state["candidate"].active_device_id == "device-a"
    login_rows = _events(state["session"].added, LOGIN)
    assert len(login_rows) == 1
    assert login_rows[0].session_id == sid
    assert login_rows[0].browser_name == "Chrome"


@pytest.mark.asyncio
async def test_second_device_blocked_while_recently_active(async_client, _otp_login_env):
    state = _otp_login_env
    first = await _login(async_client, "device-a")
    assert first.status_code == 200
    first_sid = _sid(first.json()["token"])

    second = await _login(async_client, "device-b", SAFARI_IPHONE)
    assert second.status_code == 409
    assert second.json()["detail"] == CONCURRENT_SESSION_DETAIL

    blocked = [e for e in state["sessions"].events if e["event_type"] == CONCURRENT_LOGIN_BLOCKED]
    assert len(blocked) == 1
    assert blocked[0]["device_id"] == "device-b"
    assert blocked[0]["session_id"] == first_sid
    assert blocked[0]["user_agent"].device_type == "mobile"
    assert blocked[0]["user_agent"].os_name == "iOS"
    assert "ip_hash" in blocked[0]
    assert state["sessions"].rows[first_sid].session_status == SESSION_ACTIVE
    assert state["candidate"].active_device_id == "device-a"


@pytest.mark.asyncio
async def test_second_device_blocked_by_in_progress_assessment_even_if_idle(
    async_client, _otp_login_env
):
    state = _otp_login_env
    first = await _login(async_client, "device-a")
    state["sessions"].age(_sid(first.json()["token"]), timedelta(minutes=30))
    state["sessions"].live_assessment = True

    second = await _login(async_client, "device-b")
    assert second.status_code == 409


@pytest.mark.asyncio
async def test_second_device_blocked_after_short_idle(async_client, _otp_login_env):
    """Regression: an idle dashboard (no heartbeat) must not release the lock."""
    state = _otp_login_env
    first = await _login(async_client, "device-a", MAC_SAFARI)
    first_sid = _sid(first.json()["token"])
    state["sessions"].age(first_sid, SHORT_IDLE)

    second = await _login(async_client, "device-b", IPAD_DESKTOP_SAFARI)
    assert second.status_code == 409
    assert second.json()["detail"] == CONCURRENT_SESSION_DETAIL
    assert state["sessions"].rows[first_sid].session_status == SESSION_ACTIVE


@pytest.mark.asyncio
async def test_expired_session_does_not_block(async_client, _otp_login_env):
    state = _otp_login_env
    first = await _login(async_client, "device-a")
    old_sid = _sid(first.json()["token"])
    state["sessions"].rows[old_sid].expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)

    second = await _login(async_client, "device-b")
    assert second.status_code == 200
    assert state["sessions"].rows[old_sid].session_status == SESSION_SUPERSEDED


@pytest.mark.asyncio
@pytest.mark.parametrize("idle", [timedelta(0), SHORT_IDLE], ids=["immediate", "idle-10m"])
@pytest.mark.parametrize(
    "first_ua,second_ua,second_type",
    [
        (MAC_SAFARI, IPAD_DESKTOP_SAFARI, "desktop"),
        (MAC_CHROME, IPAD_DESKTOP_CHROME, "tablet"),
        (MAC_SAFARI, IPAD_CLASSIC, "tablet"),
        (IPAD_DESKTOP_SAFARI, MAC_SAFARI, "desktop"),
        (IPAD_CLASSIC, MAC_CHROME, "desktop"),
        (CHROME_WIN, ANDROID_CHROME, "mobile"),
    ],
    ids=[
        "mac-safari->ipad-desktop-safari",
        "mac-chrome->ipad-desktop-chrome",
        "mac->ipad-classic",
        "ipad-desktop->mac",
        "ipad-classic->mac",
        "windows->android",
    ],
)
async def test_concurrent_login_device_pairs(
    async_client, _otp_login_env, first_ua, second_ua, second_type, idle
):
    """Two browsers = two devices, even when their User-Agents are identical."""
    state = _otp_login_env
    first = await _login(async_client, "device-first", first_ua)
    assert first.status_code == 200
    first_sid = _sid(first.json()["token"])
    if idle:
        state["sessions"].age(first_sid, idle)

    second = await _login(async_client, "device-second", second_ua)
    assert second.status_code == 409
    assert second.json()["detail"] == CONCURRENT_SESSION_DETAIL

    blocked = [e for e in state["sessions"].events if e["event_type"] == CONCURRENT_LOGIN_BLOCKED]
    assert len(blocked) == 1
    assert blocked[0]["device_id"] == "device-second"
    assert blocked[0]["session_id"] == first_sid
    assert blocked[0]["user_agent"].device_type == second_type
    assert state["sessions"].rows[first_sid].session_status == SESSION_ACTIVE
    assert state["candidate"].active_device_id == "device-first"


@pytest.mark.asyncio
async def test_same_browser_reentry_allowed_after_idle(async_client, _otp_login_env):
    state = _otp_login_env
    first = await _login(async_client, "device-mac", MAC_SAFARI)
    old_sid = _sid(first.json()["token"])
    state["sessions"].age(old_sid, SHORT_IDLE)

    again = await _login(async_client, "device-mac", MAC_SAFARI)
    assert again.status_code == 200
    assert state["sessions"].rows[old_sid].session_status == SESSION_SUPERSEDED
    ok = await async_client.get(DASHBOARD_URL, headers=_auth(again.json()["token"], "device-mac"))
    assert ok.status_code == 200


@pytest.mark.asyncio
async def test_otp_send_returns_409_when_other_device_idle(
    async_client, _otp_login_env, monkeypatch
):
    """OTP send refuses too once the legacy 3-minute soft lock has lapsed."""
    state = _otp_login_env
    first = await _login(async_client, "device-mac", MAC_SAFARI)
    state["sessions"].age(_sid(first.json()["token"]), SHORT_IDLE)
    state["candidate"].session_last_seen_at = datetime.now(timezone.utc) - SHORT_IDLE

    email_calls: list[str] = []

    async def fake_validate(_db, _access_code, _email):
        return None

    async def fake_find(_db, _access_code, _email):
        return state["candidate"]

    async def fake_send_email(to_email: str, otp: str) -> None:
        email_calls.append(to_email)

    monkeypatch.setattr("app.services.candidate_otp._validate_login_target", fake_validate)
    monkeypatch.setattr("app.services.candidate_otp._find_existing_login_candidate", fake_find)
    monkeypatch.setattr("app.services.candidate_otp.send_candidate_otp_email", fake_send_email)

    res = await async_client.post(
        SEND_URL,
        json=SEND_PAYLOAD,
        headers={"X-Device-Id": "device-ipad", "User-Agent": IPAD_DESKTOP_SAFARI},
    )
    assert res.status_code == 409
    assert res.json()["detail"] == CONCURRENT_SESSION_DETAIL
    assert email_calls == []


@pytest.mark.asyncio
async def test_stale_session_without_live_assessment_is_superseded(async_client, _otp_login_env):
    state = _otp_login_env
    first = await _login(async_client, "device-a")
    old_sid = _sid(first.json()["token"])
    state["sessions"].age(old_sid, timedelta(minutes=SESSION_INACTIVITY_MINUTES + 1))

    second = await _login(async_client, "device-b")
    assert second.status_code == 200
    old = state["sessions"].rows[old_sid]
    assert (old.session_status, old.logout_reason) == (SESSION_SUPERSEDED, REASON_NEW_LOGIN)
    assert old.logged_out_at is not None
    assert state["candidate"].active_device_id == "device-b"

    stale = await async_client.get(DASHBOARD_URL, headers=_auth(first.json()["token"], "device-a"))
    assert stale.status_code == 401
    assert stale.json()["detail"] == "Session ended"


@pytest.mark.asyncio
async def test_same_device_relogin_supersedes(async_client, _otp_login_env):
    state = _otp_login_env
    first = await _login(async_client, "device-a")
    state["sessions"].live_assessment = True
    second = await _login(async_client, "device-a")
    assert second.status_code == 200
    old = state["sessions"].rows[_sid(first.json()["token"])]
    assert old.session_status == SESSION_SUPERSEDED


@pytest.mark.asyncio
async def test_logout_ends_session_and_frees_other_device(async_client, _otp_login_env):
    state = _otp_login_env
    first = await _login(async_client, "device-a")
    token = first.json()["token"]
    sid = _sid(token)

    ok = await async_client.get(DASHBOARD_URL, headers=_auth(token, "device-a"))
    assert ok.status_code == 200

    logout = await async_client.post(LOGOUT_URL, headers=_auth(token, "device-a"))
    assert logout.status_code == 200
    row = state["sessions"].rows[sid]
    assert (row.session_status, row.logout_reason) == (SESSION_LOGGED_OUT, REASON_USER_LOGOUT)
    assert row.logged_out_at >= row.logged_in_at
    assert state["candidate"].active_device_id is None
    logout_rows = _events(state["session"].added, LOGOUT)
    assert len(logout_rows) == 1
    assert logout_rows[0].session_id == sid
    assert logout_rows[0].duration_seconds is not None and logout_rows[0].duration_seconds >= 0

    reused = await async_client.post(LOGOUT_URL, headers=_auth(token, "device-a"))
    assert reused.status_code == 401

    second = await _login(async_client, "device-b")
    assert second.status_code == 200
    assert state["candidate"].active_device_id == "device-b"


@pytest.mark.asyncio
async def test_logout_row_records_parsed_os_and_browser(async_client, _otp_login_env):
    state = _otp_login_env
    token = (await _login(async_client, "device-a", MAC_CHROME)).json()["token"]
    headers = {
        **_auth(token, "device-a"),
        "User-Agent": MAC_CHROME,
        "X-Browser-Info": MAC_CHROME,
        "Sec-CH-UA": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
        "Sec-CH-UA-Platform": '"macOS"',
        "Sec-CH-UA-Platform-Version": '"14.4.0"',
    }
    assert (await async_client.post(LOGOUT_URL, headers=headers)).status_code == 200
    (row,) = _events(state["session"].added, LOGOUT)
    assert row.device_type == "desktop"
    # Frozen UA says 10.15.7; the platform-version hint is authoritative.
    assert (row.os_name, row.os_version) == ("Mac OS X", "14.4")
    assert (row.browser_name, row.browser_version) == ("Chrome", "131.0.0")
    assert row.browser == MAC_CHROME


@pytest.mark.asyncio
async def test_token_rejected_from_other_device(async_client, _otp_login_env):
    first = await _login(async_client, "device-a")
    res = await async_client.get(DASHBOARD_URL, headers=_auth(first.json()["token"], "device-b"))
    assert res.status_code == 401
    assert res.json()["detail"] == "Session ended"

    missing = await async_client.get(
        DASHBOARD_URL, headers={"Authorization": f"Bearer {first.json()['token']}"}
    )
    assert missing.status_code == 401


@pytest.mark.asyncio
async def test_legacy_token_without_sid_still_accepted(async_client, _otp_login_env):
    token = issue_candidate_token(_otp_login_env["candidate"])
    assert "sid" not in jwt.decode(token, options={"verify_signature": False})
    res = await async_client.get(DASHBOARD_URL, headers=_auth(token, "any"))
    assert res.status_code == 200


@pytest.mark.asyncio
async def test_hr_reset_revokes_sessions(async_client, _otp_login_env, monkeypatch):
    from app.auth import HRUserContext, get_current_hr_user

    state = _otp_login_env
    first = await _login(async_client, "device-a")
    state["sessions"].live_assessment = True
    hr = HRUserContext(user_id=uuid4(), corporate_id=state["candidate"].corporate_id, role="hr")

    async def fake_get(_db, _id):
        return state["candidate"]

    async def fake_reset(_db, cand):
        return cand

    async def no_retry(fn, session=None):
        return await fn()

    monkeypatch.setattr("app.api.v1.notifications.CandidateService.get_candidate", fake_get)
    monkeypatch.setattr("app.api.v1.notifications.CandidateService.reset_assessment", fake_reset)
    monkeypatch.setattr("app.api.v1.notifications.retry_on_deadlock", no_retry)
    monkeypatch.setattr(
        "app.api.v1.notifications.storage_service.purge_cached_reports", lambda *_a: None
    )
    app.dependency_overrides[get_current_hr_user] = lambda: hr
    try:
        res = await async_client.post(f"/api/v1/admin/candidates/{state['candidate'].id}/reset")
    finally:
        app.dependency_overrides.pop(get_current_hr_user, None)
    assert res.status_code == 200
    row = state["sessions"].rows[_sid(first.json()["token"])]
    assert (row.session_status, row.logout_reason) == (SESSION_REVOKED, REASON_ADMIN_RESET)
    assert state["candidate"].active_device_id is None

    revoked = await async_client.get(DASHBOARD_URL, headers=_auth(first.json()["token"], "device-a"))
    assert revoked.status_code == 401

    # Escape hatch: another device may log in once HR has reset.
    second = await _login(async_client, "device-b")
    assert second.status_code == 200
