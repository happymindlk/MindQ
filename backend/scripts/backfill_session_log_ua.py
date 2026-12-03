"""Backfill parsed User-Agent columns on ``candidate_session_logs`` rows.

Two kinds of row have NULL ``device_type`` / ``os_*`` / ``browser_*`` but a
raw UA somewhere:

* Rows written before 20261130120000_candidate_sessions_telemetry keep the
  raw UA in ``browser`` (the SPA's ``X-Browser-Info`` mirror).
* SESSION_END / MODULE_TIMEOUT rows written before the raw UA was copied onto
  them have an empty ``browser``; their linked ``candidate_sessions`` row may
  still hold it in ``user_agent``.

Parsing needs the uap-core regex corpus, so it runs here rather than in SQL.
Linking ``session_id`` is plain SQL; see docs/SESSION_LOG_TELEMETRY.md. Rows
with no raw UA in either place have no source data and stay NULL.

Usage (from backend/ with venv active):
  python -m scripts.backfill_session_log_ua            # dry run: counts only
  python -m scripts.backfill_session_log_ua --apply    # write parsed columns

Idempotent: only rows with ``device_type IS NULL`` are touched, and every
column is written through ``COALESCE`` so a value already present is never
overwritten.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.candidate_session import CandidateSession
from app.models.candidate_session_log import CandidateSessionLog
from app.services.user_agent import UserAgentInfo, parse_user_agent

BATCH = 500

_log = CandidateSessionLog
_raw_browser = func.nullif(func.btrim(_log.browser), "")
_raw_session_ua = func.nullif(func.btrim(CandidateSession.user_agent), "")


def pick_raw(browser: str | None, session_ua: str | None) -> tuple[str | None, str | None]:
    """Choose the raw UA to parse and the ``browser`` value to fill.

    Args:
        browser: The log row's own raw UA (``browser``).
        session_ua: ``candidate_sessions.user_agent`` of the linked session.

    Returns:
        ``(raw, fill_browser)``: the text to parse (None when there is no
        source), and the session UA to copy into an empty ``browser``.
    """
    own = (browser or "").strip() or None
    linked = (session_ua or "").strip() or None
    if own:
        return own, None
    return linked, linked


def update_values(info: UserAgentInfo, fill_browser: str | None) -> dict[str, Any]:
    """``UPDATE ... SET`` values for one row; never overwrites a present value.

    Args:
        info: Parsed UA for the row.
        fill_browser: Raw UA to copy into ``browser`` when it is empty.

    Returns:
        Column → ``COALESCE(column, value)`` mapping.
    """
    values: dict[str, Any] = {
        name: func.coalesce(getattr(_log, name), value)
        for name, value in info.as_columns().items()
        if value is not None
    }
    if fill_browser:
        values["browser"] = func.coalesce(_raw_browser, fill_browser)
    return values


def _candidates_stmt(last_id: Any) -> Any:
    stmt = (
        select(_log.id, _log.browser, CandidateSession.user_agent)
        .outerjoin(CandidateSession, CandidateSession.id == _log.session_id)
        .where(
            _log.device_type.is_(None),
            or_(_raw_browser.is_not(None), _raw_session_ua.is_not(None)),
        )
        .order_by(_log.id)
        .limit(BATCH)
    )
    if last_id is not None:
        stmt = stmt.where(_log.id > last_id)
    return stmt


async def backfill(db: AsyncSession, *, apply: bool) -> Counter[str]:
    """Parse and (when ``apply``) write UA columns for every eligible row.

    Args:
        db: Open async session.
        apply: Write changes; otherwise only count (no UPDATE, no commit).

    Returns:
        Tally keyed by parsed ``device_type`` (``unparsed`` when none), plus
        ``from_session`` for rows whose UA came from ``candidate_sessions``.
    """
    tally: Counter[str] = Counter()
    last_id = None
    while True:
        rows = (await db.execute(_candidates_stmt(last_id))).all()
        if not rows:
            break
        for row_id, browser, session_ua in rows:
            raw, fill_browser = pick_raw(browser, session_ua)
            info = parse_user_agent(raw)
            if not info.device_type:
                tally["unparsed"] += 1
                continue
            tally[info.device_type] += 1
            if fill_browser:
                tally["from_session"] += 1
            if apply:
                await db.execute(
                    update(_log)
                    .where(_log.id == row_id, _log.device_type.is_(None))
                    .values(**update_values(info, fill_browser))
                    .execution_options(synchronize_session=False)
                )
        last_id = rows[-1][0]
        if apply:
            await db.commit()
    return tally


async def run(apply: bool) -> None:
    from app.database import SessionLocal

    async with SessionLocal() as db:
        tally = await backfill(db, apply=apply)
    from_session = tally.pop("from_session", 0)
    total = sum(tally.values())
    mode = "updated" if apply else "would update"
    print(f"{mode} {total - tally['unparsed']} of {total} rows ({from_session} via candidate_sessions)")
    for device_type, count in sorted(tally.items()):
        print(f"  {device_type}: {count}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="write changes (default: dry run)")
    asyncio.run(run(parser.parse_args().apply))


if __name__ == "__main__":
    main()
