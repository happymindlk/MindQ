"""candidate_sessions service: sweep rules, R1 decision, schema validation."""
from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.schemas.candidate import CandidateAuthOtpSendRequest, CandidateAuthOtpVerifyRequest
from app.services import candidate_sessions as cs


class _RecordingDB:
    def __init__(self, rowcounts=(2, 3)):
        self.calls: list[tuple[str, dict]] = []
        self._rowcounts = list(rowcounts)
        self.commits = 0

    async def execute(self, stmt, params=None):
        self.calls.append((str(stmt), params or {}))
        return SimpleNamespace(rowcount=self._rowcounts.pop(0))

    async def commit(self):
        self.commits += 1


def test_inactivity_window_is_90_minutes():
    assert cs.SESSION_INACTIVITY_MINUTES == 90


@pytest.mark.asyncio
async def test_sweep_expires_before_abandoning_and_logs_session_end():
    db = _RecordingDB()
    counts = await cs.sweep_stale_sessions(db)
    assert counts == {"expired": 2, "abandoned": 3}
    assert db.commits == 1

    (expired_sql, expired_params), (abandoned_sql, abandoned_params) = db.calls
    assert expired_params == {"status": "EXPIRED", "reason": "TOKEN_EXPIRED"}
    assert "s.expires_at < now()" in expired_sql
    assert "greatest(s.expires_at, s.logged_in_at)" in expired_sql

    assert abandoned_params["status"] == "ABANDONED"
    assert abandoned_params["reason"] == "INACTIVITY"
    assert abandoned_params["inactivity_minutes"] == 90
    assert "s.last_seen_at < now() - make_interval(mins => :inactivity_minutes)" in abandoned_sql
    assert "greatest(s.last_seen_at, s.logged_in_at)" in abandoned_sql

    for sql in (expired_sql, abandoned_sql):
        assert "where s.session_status = 'ACTIVE'" in sql
        assert "'SESSION_END'" in sql


@pytest.mark.parametrize(
    "sql", [cs.SWEEP_EXPIRED_SQL, cs.SWEEP_ABANDONED_SQL], ids=["expired", "abandoned"]
)
def test_sweep_copies_device_telemetry_and_raw_ua_onto_session_end(sql):
    """SESSION_END rows carry the session's parsed UA columns and raw UA text."""
    import re

    def _cols(text: str) -> list[str]:
        return [c.strip().removeprefix("s.") for c in text.split(",") if c.strip()]

    returning = _cols(re.search(r"returning(.*?)\)\s*insert", sql, re.S).group(1))
    inserted = _cols(re.search(r"candidate_session_logs \((.*?)\)", sql, re.S).group(1))
    select_list = re.search(r"select (.*?)\s+from ended", sql, re.S).group(1)
    # The duration expression has its own commas; collapse it to one item.
    selected = _cols(re.sub(r"greatest\(0,.*?::int", "duration", select_list, flags=re.S))
    assert len(inserted) == len(selected)
    pairs = dict(zip(inserted, selected))
    for column in ("device_type", "os_name", "os_version", "browser_name", "browser_version"):
        assert column in returning
        assert pairs[column] == column
    assert "user_agent" in returning
    assert pairs["browser"] == "user_agent"
    assert pairs["session_id"] == "id"


@pytest.mark.asyncio
async def test_sweep_tolerates_unknown_rowcount():
    db = _RecordingDB(rowcounts=(-1, None))
    assert await cs.sweep_stale_sessions(db) == {"expired": 0, "abandoned": 0}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bound,incoming,live,still_live,blocked",
    [
        (None, "dev-b", True, True, False),  # legacy unbound session never blocks
        ("dev-a", "dev-a", True, True, False),  # same device
        ("dev-a", "dev-b", False, False, False),  # expired / inactive, no assessment
        ("dev-a", "dev-b", True, False, True),  # assessment in progress
        ("dev-a", "dev-b", False, True, True),  # session still ACTIVE (even if idle)
        ("dev-a", None, False, True, True),  # missing device header counts as different
    ],
)
async def test_blocks_new_device_matrix(monkeypatch, bound, incoming, live, still_live, blocked):
    async def fake_live(_db, _cid):
        return live

    async def fake_still_live(_db, _sid):
        return still_live

    monkeypatch.setattr(cs, "has_live_assessment", fake_live)
    monkeypatch.setattr(cs, "_session_still_live", fake_still_live)
    active = SimpleNamespace(id=uuid4(), device_id=bound)
    assert await cs._blocks_new_device(None, active, uuid4(), incoming) is blocked


@pytest.mark.asyncio
async def test_session_still_live_checks_ttl_and_inactivity_not_three_minutes():
    """Regression (Mac + iPad): liveness must not be the old 3-minute window."""
    captured: list[str] = []

    class _DB:
        async def execute(self, stmt):
            captured.append(str(stmt.compile(compile_kwargs={"literal_binds": True})))
            return SimpleNamespace(scalar=lambda: True)

    assert await cs._session_still_live(_DB(), uuid4()) is True
    sql = captured[0]
    assert "expires_at > now()" in sql
    assert "interval '90 minutes'" in sql
    assert "seconds" not in sql


def test_normalize_device_id_caps_and_trims():
    assert cs.normalize_device_id("  ") is None
    assert cs.normalize_device_id(None) is None
    assert cs.normalize_device_id(" x" + "y" * 100) == ("x" + "y" * 100)[:64]


def test_candidate_auth_email_is_lowercased_and_verify_forbids_extra():
    base = {
        "first_name": "Ada",
        "full_name": "Ada Lovelace",
        "email": "  Ada@Example.COM ",
        "access_code": "HM-1",
        "terms_accepted": True,
    }
    assert CandidateAuthOtpSendRequest(**base).email == "ada@example.com"
    verify = {**base, "temp_token": "t" * 24, "otp_code": "123456"}
    assert CandidateAuthOtpVerifyRequest(**verify).email == "ada@example.com"
    with pytest.raises(ValueError):
        CandidateAuthOtpVerifyRequest(**verify, unexpected="x")
