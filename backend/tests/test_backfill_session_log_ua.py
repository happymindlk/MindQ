"""scripts.backfill_session_log_ua: legacy candidate_session_logs UA backfill."""
from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql import Select, Update

from scripts.backfill_session_log_ua import backfill, pick_raw

CHROME_WIN = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
SAFARI_IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
)


class _FakeDB:
    """Serves one page of candidate rows, then records UPDATEs and commits."""

    def __init__(self, rows):
        self._pages = [rows, []]
        self.selects: list[str] = []
        self.updates: list[Update] = []
        self.commits = 0

    async def execute(self, stmt):
        if isinstance(stmt, Select):
            self.selects.append(_sql(stmt))
            return SimpleNamespace(all=lambda page=self._pages.pop(0): page)
        assert isinstance(stmt, Update)
        self.updates.append(stmt)
        return SimpleNamespace(rowcount=1)

    async def commit(self):
        self.commits += 1


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect())).lower()


def _params(stmt: Update) -> dict:
    return stmt.compile(dialect=postgresql.dialect()).params


def test_pick_raw_prefers_row_browser_over_session_ua():
    assert pick_raw("  " + CHROME_WIN + " ", SAFARI_IPHONE) == (CHROME_WIN, None)
    assert pick_raw(None, SAFARI_IPHONE) == (SAFARI_IPHONE, SAFARI_IPHONE)
    assert pick_raw("   ", " " + SAFARI_IPHONE) == (SAFARI_IPHONE, SAFARI_IPHONE)
    assert pick_raw("", None) == (None, None)


@pytest.mark.asyncio
async def test_select_targets_only_null_device_type_with_a_source():
    db = _FakeDB([])
    await backfill(db, apply=True)
    (sql,) = db.selects
    assert "candidate_session_logs.device_type is null" in sql
    assert "left outer join candidate_sessions" in sql
    assert "candidate_sessions.user_agent" in sql
    assert db.updates == [] and db.commits == 0


@pytest.mark.asyncio
async def test_dry_run_counts_but_writes_nothing():
    db = _FakeDB([(uuid4(), CHROME_WIN, None), (uuid4(), None, SAFARI_IPHONE)])
    tally = await backfill(db, apply=False)
    assert tally == {"desktop": 1, "mobile": 1, "from_session": 1}
    assert db.updates == []
    assert db.commits == 0


@pytest.mark.asyncio
async def test_apply_never_overwrites_existing_values():
    row_id = uuid4()
    db = _FakeDB([(row_id, CHROME_WIN, None)])
    await backfill(db, apply=True)
    (stmt,) = db.updates
    sql = _sql(stmt)
    # Re-checked at write time, so a concurrent writer wins.
    assert "where candidate_session_logs.id =" in sql
    assert "and candidate_session_logs.device_type is null" in sql
    for column in ("device_type", "os_name", "os_version", "browser_name", "browser_version"):
        assert f"{column}=coalesce(candidate_session_logs.{column}," in sql
    # Row already had its own raw UA: ``browser`` is left alone.
    assert "browser=" not in sql.replace("browser_name=", "").replace("browser_version=", "")
    values = set(_params(stmt).values())
    assert {"desktop", "Windows", "Chrome", "131.0.0"} <= values
    assert db.commits == 1


@pytest.mark.asyncio
async def test_apply_uses_session_user_agent_and_fills_empty_browser():
    db = _FakeDB([(uuid4(), None, SAFARI_IPHONE)])
    tally = await backfill(db, apply=True)
    assert tally["from_session"] == 1
    (stmt,) = db.updates
    sql = _sql(stmt)
    assert "browser=coalesce(nullif(btrim(candidate_session_logs.browser)" in sql
    values = set(_params(stmt).values())
    assert {"mobile", "iOS", "Mobile Safari", SAFARI_IPHONE} <= values


@pytest.mark.asyncio
async def test_rows_without_any_source_are_skipped():
    # Defensive: the SELECT already filters these out.
    db = _FakeDB([(uuid4(), "", None)])
    tally = await backfill(db, apply=True)
    assert tally == {"unparsed": 1}
    assert db.updates == []
