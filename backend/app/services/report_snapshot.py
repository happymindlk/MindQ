"""Persist and load pre-computed MindQ Report JSON for instant View Report."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.candidate import Candidate
from app.models.candidate_report import CandidateReport
from app.schemas.mindq_report import REPORT_SNAPSHOT_SCHEMA, MindQReportResponse
from app.services.report_cache import report_cache_key

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def read_report_snapshot(
    session: AsyncSession, candidate_id: UUID
) -> MindQReportResponse | None:
    """Return a cached report payload when one exists and is viewable.

    Args:
        session: Async database session.
        candidate_id: Candidate whose snapshot should be loaded.

    Returns:
        Parsed ``MindQReportResponse``, or ``None`` when missing / incomplete
        (``generating``, ``pending``, or ``failed``) so live assembly can retry.
    """
    row = (
        await session.execute(
            select(CandidateReport).where(CandidateReport.candidate_id == candidate_id)
        )
    ).scalar_one_or_none()
    return snapshot_from_row(row, candidate_id)


def snapshot_from_row(
    row: CandidateReport | None, candidate_id: UUID
) -> MindQReportResponse | None:
    """Parse an already-loaded ``candidate_reports`` row into a servable report.

    Lets callers that fetched the row in a wider query (the report-data route
    loads it with the candidate) skip a second round trip.

    Args:
        row: Snapshot row, or None when the candidate has none.
        candidate_id: Candidate the row belongs to (for logging).

    Returns:
        Parsed ``MindQReportResponse``, or ``None`` when missing / incomplete
        / stale, so the caller assembles the report live.
    """
    if row is None:
        return None
    # Guard against non-CandidateReport rows (e.g. mocked execute side-effects)
    # so View Report falls through to live assembly instead of AttributeError.
    if not hasattr(row, "payload") or not hasattr(row, "synthesis_status"):
        return None
    # Incomplete / failed snapshots must not short-circuit live assembly — HR
    # still needs scores, and reopen should retry synthesis after cooldown.
    if row.synthesis_status in ("generating", "pending", "failed"):
        return None
    try:
        report = MindQReportResponse.model_validate(row.payload)
    except Exception:
        logger.exception(
            "report_snapshot_invalid candidate_id=%s", candidate_id
        )
        return None
    if snapshot_is_stale(report):
        logger.info("report_snapshot_stale candidate_id=%s", candidate_id)
        return None
    return report


def snapshot_is_stale(report: MindQReportResponse) -> bool:
    """True for a snapshot that must never short-circuit live assembly.

    A score-masked payload (any module withheld on a report that is not an
    Incomplete-after-deadline one, or an Incomplete one with nothing
    released) was written while results were still withheld. Serving it
    after the deadline would show "View Report" with an empty breakdown and
    no synthesis, and would stop report opens from queueing the refresh that
    fixes it.

    Args:
        report: Parsed snapshot payload.

    Returns:
        Whether the caller should assemble the report live instead.
    """
    if report.snapshot_schema < REPORT_SNAPSHOT_SCHEMA:
        # Assembled by older rules (e.g. a 32/32 auto-submit shown as
        # "Timed Out / Incomplete"): rebuild live once.
        return True
    rows = report.competency_breakdown
    if report.incomplete:
        return not any(row.scores_released for row in rows)
    return any(not row.scores_released for row in rows)


async def upsert_report_snapshot(
    session: AsyncSession,
    candidate: Candidate,
    report: MindQReportResponse,
    *,
    pdf_cache_key: str | None = None,
    only_if_older_than: datetime | None = None,
    commit: bool = True,
) -> None:
    """Write (or refresh) the pre-computed report JSON for a candidate.

    Args:
        session: Async database session.
        candidate: Candidate the report belongs to.
        report: Fully assembled MindQ Report payload.
        pdf_cache_key: Optional content-addressed PDF storage key.
        only_if_older_than: When set, an existing row is only overwritten if
            it was last updated before this time. View-path writes pass the
            moment assembly started so they never clobber a newer snapshot
            the background prewarmer wrote meanwhile.
        commit: When False, leave the transaction open for the caller (used
            inside a savepoint on the request path).
    """
    if report.synthesis_status == "generating":
        # Do not persist a half-built narrative that would churn on every view.
        return
    payload = report.model_dump(mode="json")
    cache_key = pdf_cache_key or report_cache_key(report).key
    now = _utcnow()
    stmt = (
        insert(CandidateReport)
        .values(
            corporate_id=candidate.corporate_id,
            candidate_id=candidate.id,
            package_id=candidate.package_id,
            payload=payload,
            pdf_cache_key=cache_key,
            synthesis_status=report.synthesis_status,
            generated_at=now,
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=["candidate_id"],
            set_={
                "payload": payload,
                "pdf_cache_key": cache_key,
                "synthesis_status": report.synthesis_status,
                "package_id": candidate.package_id,
                "corporate_id": candidate.corporate_id,
                "updated_at": now,
            },
            where=(
                CandidateReport.updated_at < only_if_older_than
                if only_if_older_than is not None
                else None
            ),
        )
    )
    await session.execute(stmt)
    if commit:
        await session.commit()
    logger.info(
        "report_snapshot_upserted candidate_id=%s synthesis_status=%s",
        candidate.id,
        report.synthesis_status,
    )
