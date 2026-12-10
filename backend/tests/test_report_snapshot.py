"""Pre-computed MindQ Report JSON snapshot helpers."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.schemas.mindq_report import REPORT_SNAPSHOT_SCHEMA, MindQReportResponse
from app.services import report_snapshot


def _report(candidate_id, **overrides) -> MindQReportResponse:
    base = dict(
        candidate_id=candidate_id,
        company_name="Acme",
        candidate_full_name="Pat Lee",
        candidate_email="pat@ex.com",
        target_role="Analyst",
        total_assessments_completed=1,
        executive_summary="Strong SQL fundamentals.",
        synthesis_status="ok",
        snapshot_schema=REPORT_SNAPSHOT_SCHEMA,
    )
    base.update(overrides)
    return MindQReportResponse(**base)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["generating", "pending", "failed"])
async def test_read_report_snapshot_returns_none_when_incomplete(status):
    candidate_id = uuid4()
    row = SimpleNamespace(
        synthesis_status=status,
        payload=_report(candidate_id).model_dump(mode="json"),
    )
    session = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = row
    session.execute = AsyncMock(return_value=result)

    assert await report_snapshot.read_report_snapshot(session, candidate_id) is None


@pytest.mark.asyncio
async def test_read_report_snapshot_returns_parsed_payload():
    candidate_id = uuid4()
    report = _report(candidate_id)
    row = SimpleNamespace(
        synthesis_status="ok",
        payload=report.model_dump(mode="json"),
    )
    session = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = row
    session.execute = AsyncMock(return_value=result)

    loaded = await report_snapshot.read_report_snapshot(session, candidate_id)
    assert loaded is not None
    assert loaded.candidate_id == candidate_id
    assert loaded.executive_summary == "Strong SQL fundamentals."


def test_snapshot_from_older_schema_is_stale():
    """Snapshots built before the 32/32 auto-submit fix rebuild live once."""
    candidate_id = uuid4()
    payload = _report(candidate_id).model_dump(mode="json")
    payload.pop("snapshot_schema")
    row = SimpleNamespace(synthesis_status="ok", payload=payload)
    assert report_snapshot.snapshot_from_row(row, candidate_id) is None
    current = SimpleNamespace(
        synthesis_status="ok", payload=_report(candidate_id).model_dump(mode="json")
    )
    assert report_snapshot.snapshot_from_row(current, candidate_id) is not None


@pytest.mark.parametrize(
    ("synthesis", "expected"),
    [
        ("ok", "ready"),
        ("skipped", "ready"),
        ("held_for_review", "ready"),
        ("generating", "generating"),
        ("pending", "generating"),
        ("failed", "failed"),
    ],
)
def test_report_status_follows_synthesis_status(synthesis, expected):
    report = _report(uuid4(), synthesis_status=synthesis)
    assert report.report_status == expected
    dumped = report.model_dump(mode="json")
    assert dumped["report_status"] == expected
    # Stored payloads (with the computed key) still parse.
    assert MindQReportResponse.model_validate(dumped).report_status == expected


@pytest.mark.asyncio
async def test_upsert_skips_generating_payloads():
    candidate = SimpleNamespace(id=uuid4(), corporate_id=uuid4(), package_id=uuid4())
    session = AsyncMock()
    await report_snapshot.upsert_report_snapshot(
        session, candidate, _report(candidate.id, synthesis_status="generating")
    )
    session.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_upsert_persists_held_for_review_with_pdf_cache_key():
    candidate = SimpleNamespace(id=uuid4(), corporate_id=uuid4(), package_id=uuid4())
    session = AsyncMock()
    report = _report(candidate.id, synthesis_status="held_for_review")

    await report_snapshot.upsert_report_snapshot(
        session, candidate, report, pdf_cache_key="abc123pdfkey"
    )

    session.execute.assert_awaited_once()
    session.commit.assert_awaited_once()
    stmt = session.execute.await_args.args[0]
    compiled = str(stmt.compile(compile_kwargs={"literal_binds": False}))
    assert "candidate_reports" in compiled.lower() or "INSERT" in compiled.upper()


@pytest.mark.asyncio
async def test_upsert_only_if_older_than_guards_update_and_skips_commit():
    """View-path writes must not overwrite a snapshot updated after they began."""
    from datetime import datetime, timezone

    from sqlalchemy.dialects import postgresql

    candidate = SimpleNamespace(id=uuid4(), corporate_id=uuid4(), package_id=uuid4())
    session = AsyncMock()
    report = _report(candidate.id)

    await report_snapshot.upsert_report_snapshot(
        session,
        candidate,
        report,
        only_if_older_than=datetime(2026, 12, 1, tzinfo=timezone.utc),
        commit=False,
    )

    session.execute.assert_awaited_once()
    session.commit.assert_not_awaited()
    stmt = session.execute.await_args.args[0]
    compiled = str(stmt.compile(dialect=postgresql.dialect())).lower()
    assert "on conflict (candidate_id) do update" in compiled
    assert "where candidate_reports.updated_at <" in compiled
