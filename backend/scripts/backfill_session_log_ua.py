"""Backfill parsed User-Agent columns on legacy ``candidate_session_logs`` rows.

Rows written before 20261130120000_candidate_sessions_telemetry have the raw
UA in ``browser`` (the SPA's ``X-Browser-Info`` mirror) but NULL
``device_type`` / ``os_*`` / ``browser_*``. Parsing needs the uap-core regex
corpus, so it runs here rather than in SQL. Linking ``session_id`` is plain
SQL; see docs/SESSION_LOG_TELEMETRY.md.

Usage (from backend/ with venv active):
  python -m scripts.backfill_session_log_ua            # dry run: counts only
  python -m scripts.backfill_session_log_ua --apply    # write parsed columns

Idempotent: only rows with ``device_type IS NULL`` and a non-empty
``browser`` are touched, and already-parsed columns are never overwritten.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter

from sqlalchemy import func, select, update

from app.database import SessionLocal
from app.models.candidate_session_log import CandidateSessionLog
from app.services.user_agent import parse_user_agent

BATCH = 500


async def run(apply: bool) -> None:
    tally: Counter[str] = Counter()
    last_id = None
    async with SessionLocal() as db:
        while True:
            stmt = (
                select(CandidateSessionLog.id, CandidateSessionLog.browser)
                .where(
                    CandidateSessionLog.device_type.is_(None),
                    func.length(func.btrim(CandidateSessionLog.browser)) > 0,
                )
                .order_by(CandidateSessionLog.id)
                .limit(BATCH)
            )
            if last_id is not None:
                stmt = stmt.where(CandidateSessionLog.id > last_id)
            rows = (await db.execute(stmt)).all()
            if not rows:
                break
            for row_id, raw in rows:
                info = parse_user_agent(raw, source="client_hint")
                tally[info.device_type or "unparsed"] += 1
                if apply and info.device_type:
                    await db.execute(
                        update(CandidateSessionLog)
                        .where(
                            CandidateSessionLog.id == row_id,
                            CandidateSessionLog.device_type.is_(None),
                        )
                        .values(**info.as_columns())
                    )
            last_id = rows[-1][0]
            if apply:
                await db.commit()
    total = sum(tally.values())
    mode = "updated" if apply else "would update"
    print(f"{mode} {total - tally['unparsed']} of {total} legacy rows")
    for device_type, count in sorted(tally.items()):
        print(f"  {device_type}: {count}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="write changes (default: dry run)")
    asyncio.run(run(parser.parse_args().apply))


if __name__ == "__main__":
    main()
