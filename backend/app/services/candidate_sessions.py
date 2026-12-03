"""Candidate portal session lifecycle (``public.candidate_sessions``).

Every timestamp here is written by Postgres ``now()`` so login, heartbeat
and logout times never depend on the candidate's clock or the app host.

Lifecycle::

    ACTIVE ──logout──────────────▶ LOGGED_OUT  / USER_LOGOUT
           ──token TTL elapsed───▶ EXPIRED     / TOKEN_EXPIRED  (logged_out_at = expires_at)
           ──90 min no requests──▶ ABANDONED   / INACTIVITY     (logged_out_at = last_seen_at)
           ──new login (allowed)─▶ SUPERSEDED  / NEW_LOGIN
           ──HR/admin reset──────▶ REVOKED     / ADMIN_RESET

Single-device rule (strict while ACTIVE): a login from a *different* device
(``X-Device-Id``) is refused (409) while the current ACTIVE session either
has an IN_PROGRESS, unexpired module, or is itself still live — token not
expired and a request within ``SESSION_INACTIVITY_MINUTES``. The lock is
released only by logout, token expiry, inactivity, or an HR/admin reset;
a short idle (e.g. a backgrounded Safari tab) never frees it. The refusal is
audited as ``CONCURRENT_LOGIN_BLOCKED`` with the requesting device's
telemetry. Device identity never uses the User-Agent (telemetry only).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from uuid import UUID

from fastapi import Request
from sqlalchemy import exists, func, insert, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.candidate import Candidate
from app.models.candidate_progress import CandidateProgress
from app.models.candidate_session import (
    REASON_NEW_LOGIN,
    SESSION_ACTIVE,
    SESSION_SUPERSEDED,
    CandidateSession,
)
from app.services.session_log import (
    CONCURRENT_LOGIN_BLOCKED,
    device_headers,
    hash_client_ip,
    record_session_event,
)
from app.services.user_agent import UserAgentInfo, resolve_user_agent

logger = logging.getLogger(__name__)

#: R2 — ACTIVE sessions with no authenticated request for this long are ABANDONED.
SESSION_INACTIVITY_MINUTES = 90
#: Heartbeat write throttle (matches ``auth.LAST_SEEN_THROTTLE_SECONDS``).
SESSION_TOUCH_THROTTLE_SECONDS = 60

IN_PROGRESS_STATUS = "IN_PROGRESS"

CONCURRENT_SESSION_DETAIL = (
    "An assessment session is already active on another device. Close it there, "
    "or ask your HR contact to reset your session."
)


class ConcurrentSessionError(Exception):
    """Raised when a second device tries to log in during a live session."""

    detail = CONCURRENT_SESSION_DETAIL


def normalize_device_id(device_id: str | None) -> str | None:
    """Trim and cap a device id to the ``varchar(64)`` column width."""
    value = (device_id or "").strip()
    return value[:64] or None


async def get_active_session(
    db: AsyncSession, candidate_id: UUID, *, for_update: bool = False
) -> CandidateSession | None:
    """Return the candidate's single ACTIVE session, if any."""
    stmt = select(CandidateSession).where(
        CandidateSession.candidate_id == candidate_id,
        CandidateSession.session_status == SESSION_ACTIVE,
    )
    if for_update:
        stmt = stmt.with_for_update()
    return (await db.execute(stmt)).scalars().first()


async def has_live_assessment(db: AsyncSession, candidate_id: UUID) -> bool:
    """True when a module is IN_PROGRESS and its timer has not run out."""
    stmt = select(
        exists().where(
            CandidateProgress.candidate_id == candidate_id,
            CandidateProgress.status == IN_PROGRESS_STATUS,
            or_(
                CandidateProgress.expires_at.is_(None),
                CandidateProgress.expires_at > func.now(),
            ),
        )
    )
    return bool((await db.execute(stmt)).scalar())


async def _session_still_live(db: AsyncSession, session_id: UUID) -> bool:
    """True while the session is unexpired and not yet inactive.

    Mirrors the sweep predicates inline (TTL + ``SESSION_INACTIVITY_MINUTES``)
    so the answer is correct even before ``sweep_stale_sessions`` has run.
    """
    stmt = select(
        exists().where(
            CandidateSession.id == session_id,
            CandidateSession.expires_at > func.now(),
            CandidateSession.last_seen_at
            > func.now() - text(f"interval '{SESSION_INACTIVITY_MINUTES} minutes'"),
        )
    )
    return bool((await db.execute(stmt)).scalar())


async def _blocks_new_device(
    db: AsyncSession, active: CandidateSession, candidate_id: UUID, device_id: str | None
) -> bool:
    """R1: a different device is refused while the active session is live.

    Live = an IN_PROGRESS unexpired module, or the session itself is
    unexpired and was seen within ``SESSION_INACTIVITY_MINUTES``. Same device
    or an unbound (legacy) session never blocks.
    """
    bound = normalize_device_id(active.device_id)
    if not bound or bound == normalize_device_id(device_id):
        return False
    return await has_live_assessment(db, candidate_id) or await _session_still_live(
        db, active.id
    )


async def login_would_be_blocked(
    db: AsyncSession, candidate_id: UUID, device_id: str | None
) -> bool:
    """Read-only R1 pre-check (OTP send): would ``open_session`` refuse?"""
    active = await get_active_session(db, candidate_id)
    if active is None:
        return False
    return await _blocks_new_device(db, active, candidate_id, device_id)


async def close_session(
    db: AsyncSession, session_id: UUID, *, status: str, reason: str
) -> CandidateSession | None:
    """End one ACTIVE session at DB ``now()``. Idempotent (no-op if not ACTIVE).

    Caller owns the transaction.

    Returns:
        The updated row, or None when it was already closed / missing.
    """
    result = await db.execute(
        update(CandidateSession)
        .where(
            CandidateSession.id == session_id,
            CandidateSession.session_status == SESSION_ACTIVE,
        )
        .values(
            session_status=status,
            logout_reason=reason,
            logged_out_at=func.greatest(func.now(), CandidateSession.logged_in_at),
        )
        .returning(CandidateSession)
        .execution_options(synchronize_session=False)
    )
    return result.scalars().first()


async def close_all_for_candidate(
    db: AsyncSession, candidate_id: UUID, *, status: str, reason: str
) -> int:
    """End every ACTIVE session for a candidate (HR/admin reset). Caller commits."""
    result = await db.execute(
        update(CandidateSession)
        .where(
            CandidateSession.candidate_id == candidate_id,
            CandidateSession.session_status == SESSION_ACTIVE,
        )
        .values(
            session_status=status,
            logout_reason=reason,
            logged_out_at=func.greatest(func.now(), CandidateSession.logged_in_at),
        )
        .execution_options(synchronize_session=False)
    )
    count = result.rowcount
    return count if isinstance(count, int) and count > 0 else 0


async def open_session(
    db: AsyncSession, candidate: Candidate, request: Request | None
) -> CandidateSession:
    """Start a new portal session, enforcing the strict single-device rule.

    Caller owns the final commit for the success path. On refusal the audit
    row is committed here (so it survives the 409) before raising.

    Raises:
        ConcurrentSessionError: another device holds a live session.
    """
    raw_device, _browser = device_headers(request)
    device_id = normalize_device_id(raw_device)
    ua = resolve_user_agent(request)
    ip_hash = hash_client_ip(request)

    active = await get_active_session(db, candidate.id, for_update=True)
    if active is not None:
        if await _blocks_new_device(db, active, candidate.id, device_id):
            await record_session_event(
                db,
                corporate_id=candidate.corporate_id,
                candidate_id=candidate.id,
                event_type=CONCURRENT_LOGIN_BLOCKED,
                device_id=device_id,
                ip_hash=ip_hash,
                session_id=active.id,
                user_agent=ua,
                request=request,
            )
            await db.commit()
            logger.info(
                "candidate_concurrent_login_blocked",
                extra={
                    "event": "candidate_concurrent_login_blocked",
                    "candidate_id": str(candidate.id),
                    "active_session_id": str(active.id),
                },
            )
            raise ConcurrentSessionError(CONCURRENT_SESSION_DETAIL)
        await close_session(db, active.id, status=SESSION_SUPERSEDED, reason=REASON_NEW_LOGIN)

    return await _insert_session(db, candidate, device_id=device_id, ip_hash=ip_hash, ua=ua)


async def _insert_session(
    db: AsyncSession,
    candidate: Candidate,
    *,
    device_id: str | None,
    ip_hash: str | None,
    ua: UserAgentInfo,
) -> CandidateSession:
    ttl = timedelta(minutes=settings.CANDIDATE_TOKEN_TTL_MINUTES)
    result = await db.execute(
        insert(CandidateSession)
        .values(
            corporate_id=candidate.corporate_id,
            candidate_id=candidate.id,
            expires_at=func.now() + ttl,
            device_id=device_id,
            ip_hash=ip_hash,
            user_agent=ua.raw,
            ua_source=ua.source,
            **ua.as_columns(),
        )
        .returning(CandidateSession)
    )
    return result.scalars().one()


async def get_session_state(
    db: AsyncSession, session_id: UUID
) -> tuple[UUID, str, str | None] | None:
    """``(candidate_id, session_status, device_id)`` for one session, or None."""
    row = (
        await db.execute(
            select(
                CandidateSession.candidate_id,
                CandidateSession.session_status,
                CandidateSession.device_id,
            ).where(CandidateSession.id == session_id)
        )
    ).first()
    return None if row is None else (row[0], row[1], row[2])


async def touch_session_throttled(db: AsyncSession, session_id: UUID) -> bool:
    """Heartbeat: bump ``last_seen_at`` to DB ``now()`` at most once a minute.

    Returns:
        True when a row was written (and committed).
    """
    stale_before = func.now() - text(f"interval '{SESSION_TOUCH_THROTTLE_SECONDS} seconds'")
    result = await db.execute(
        update(CandidateSession)
        .where(
            CandidateSession.id == session_id,
            CandidateSession.session_status == SESSION_ACTIVE,
            CandidateSession.last_seen_at < stale_before,
        )
        .values(last_seen_at=func.now())
        .returning(CandidateSession.id)
        .execution_options(synchronize_session=False)
    )
    if result.scalar_one_or_none() is None:
        return False
    await db.commit()
    return True


# One statement per rule: close the sessions and write their SESSION_END
# audit rows atomically. Expiry runs first so a session that is both stale
# and past its TTL is recorded as EXPIRED.
_SWEEP_SQL = """
with ended as (
    update public.candidate_sessions s
       set session_status = :status,
           logout_reason  = :reason,
           logged_out_at  = greatest({end_expr}, s.logged_in_at)
     where s.session_status = 'ACTIVE'
       and {predicate}
    returning s.id, s.corporate_id, s.candidate_id, s.logged_in_at, s.logged_out_at,
              s.device_id, s.ip_hash, s.user_agent, s.device_type, s.os_name,
              s.os_version, s.browser_name, s.browser_version
)
insert into public.candidate_session_logs (
    corporate_id, candidate_id, event_type, occurred_at, duration_seconds,
    device_id, ip_hash, session_id, browser, device_type, os_name, os_version,
    browser_name, browser_version
)
select corporate_id, candidate_id, 'SESSION_END', logged_out_at,
       greatest(0, floor(extract(epoch from logged_out_at - logged_in_at)))::int,
       device_id, ip_hash, id, user_agent, device_type, os_name, os_version,
       browser_name, browser_version
  from ended
"""

SWEEP_EXPIRED_SQL = _SWEEP_SQL.format(
    end_expr="s.expires_at", predicate="s.expires_at < now()"
)
SWEEP_ABANDONED_SQL = _SWEEP_SQL.format(
    end_expr="s.last_seen_at",
    predicate="s.last_seen_at < now() - make_interval(mins => :inactivity_minutes)",
)


async def sweep_stale_sessions(db: AsyncSession) -> dict[str, int]:
    """Close ACTIVE sessions past their TTL (EXPIRED) or idle 90 min (ABANDONED).

    ``logged_out_at`` is the last trustworthy server instant: ``expires_at``
    for expiry, ``last_seen_at`` for inactivity, so ungraceful exits keep an
    accurate end time.

    Returns:
        ``{"expired": n, "abandoned": m}``.
    """
    expired = await db.execute(
        text(SWEEP_EXPIRED_SQL),
        {"status": "EXPIRED", "reason": "TOKEN_EXPIRED"},
    )
    abandoned = await db.execute(
        text(SWEEP_ABANDONED_SQL),
        {
            "status": "ABANDONED",
            "reason": "INACTIVITY",
            "inactivity_minutes": SESSION_INACTIVITY_MINUTES,
        },
    )
    await db.commit()
    counts = {
        "expired": max(0, expired.rowcount or 0),
        "abandoned": max(0, abandoned.rowcount or 0),
    }
    if counts["expired"] or counts["abandoned"]:
        logger.info("candidate_sessions_swept", extra={"event": "candidate_sessions_swept", **counts})
    return counts


async def session_for_event(
    db: AsyncSession, candidate_id: UUID, at: datetime | None
) -> CandidateSession | None:
    """The portal session an event at ``at`` belongs to (latest login before it).

    Used to attach ``session_id`` and device telemetry to audit rows written
    without a request (e.g. the expiry worker's ``MODULE_TIMEOUT``).
    """
    stmt = select(CandidateSession).where(CandidateSession.candidate_id == candidate_id)
    if at is not None:
        stmt = stmt.where(CandidateSession.logged_in_at <= at)
    stmt = stmt.order_by(CandidateSession.logged_in_at.desc()).limit(1)
    return (await db.execute(stmt)).scalars().first()


def session_telemetry(portal_session: CandidateSession | None) -> dict:
    """``record_session_event`` kwargs copied from a stored portal session."""
    if portal_session is None:
        return {}
    return {
        "session_id": portal_session.id,
        "device_id": portal_session.device_id,
        "ip_hash": portal_session.ip_hash,
        # Raw UA text too, so the row can be re-parsed later (``browser``).
        "browser": portal_session.user_agent,
        "user_agent": UserAgentInfo(
            raw=portal_session.user_agent,
            source=portal_session.ua_source,
            device_type=portal_session.device_type,
            os_name=portal_session.os_name,
            os_version=portal_session.os_version,
            browser_name=portal_session.browser_name,
            browser_version=portal_session.browser_version,
        ),
    }


#: Upper bound for one sessions page.
SESSION_LIST_MAX_LIMIT = 500


async def list_sessions_for_candidate(
    db: AsyncSession, candidate_id: UUID, *, limit: int = 100, offset: int = 0
) -> list[CandidateSession]:
    """Newest-first portal sessions for one candidate (one page)."""
    limit = max(1, min(int(limit), SESSION_LIST_MAX_LIMIT))
    result = await db.execute(
        select(CandidateSession)
        .where(CandidateSession.candidate_id == candidate_id)
        .order_by(CandidateSession.logged_in_at.desc(), CandidateSession.id)
        .limit(limit)
        .offset(max(0, int(offset)))
    )
    return list(result.scalars().all())
