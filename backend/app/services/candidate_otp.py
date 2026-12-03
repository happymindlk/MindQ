"""Candidate email OTP: access-code proof, one-time code, then candidate login.

Mirrors the admin OTP discipline without a withheld session: the code is
never stored (HMAC-SHA256 keyed by SECRET_KEY and bound to the challenge),
five wrong codes lock the sign-in for a configurable window, and a new request
supersedes any open code subject to a per-email send cap.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from functools import partial
from uuid import UUID, uuid4

import jwt
from sqlalchemy import func, select, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.candidate import Candidate
from app.models.candidate_login_challenge import CandidateLoginChallenge
from app.models.package import Package
from app.schemas.candidate import CandidateOtpChallengeResponse
from app.services.admin_otp import (
    discard_challenge,
    OTP_TTL,
    SEND_WINDOW,
    apply_otp_attempt,
    cooldown_message,
    generate_otp,
    hash_otp,
    locked_message,
    send_block_reason,
)
from app.services.candidate_service import CandidateService
from fastapi import HTTPException

from app.services.candidate_session_lock import enforce_device_login
from app.services.candidate_sessions import (
    CONCURRENT_SESSION_DETAIL,
    login_would_be_blocked,
)
from app.services.email import send_candidate_otp_email, ses_configured
from app.services.otp_delivery import (
    Schedule,
    deliver_otp_in_background,
    elapsed_ms,
    log_send_timing,
    run_with_session,
)

logger = logging.getLogger("app.candidate_otp")

CANDIDATE_OTP_AUDIENCE = "mindq-candidate-otp"
CANDIDATE_OTP_TYPE = "candidate_otp"
SEND_COOLDOWN = timedelta(seconds=60)

_INVALID_TARGET = "Invalid access code or email"
_INVALID_CODE = "Invalid or expired verification code"
_INVALID_SESSION = "Invalid or expired verification session"
_LOCKED = locked_message()
_SEND_WINDOW_BLOCK = "Too many verification codes were requested. Try again later."
_MAIL_FAILED = "Could not send the verification email. Try again."


class CandidateOtpError(Exception):
    """Mapped to an HTTP error by the candidate routes. Detail is client-safe."""

    def __init__(
        self, status_code: int, detail: str, *, retry_after: int | None = None
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.retry_after = retry_after


def issue_candidate_otp_token(challenge_id: UUID, email: str, access_code: str) -> str:
    """Sign a five-minute token that only the login route accepts.

    Args:
        challenge_id: Row that holds the HMAC.
        email: Normalized candidate email the code was sent to.
        access_code: Access code submitted with the request.

    Returns:
        HS256 JWT. Audience and type are not those of a candidate session.
    """
    now = datetime.now(timezone.utc)
    payload = {
        "sub": email,
        "challenge_id": str(challenge_id),
        "email": email,
        "access_code": access_code,
        "typ": CANDIDATE_OTP_TYPE,
        "aud": CANDIDATE_OTP_AUDIENCE,
        "iat": now,
        "exp": now + OTP_TTL,
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm="HS256")


def decode_candidate_otp_token(token: str) -> tuple[UUID, str, str]:
    """Verify a temp token and return its challenge, email, and access code.

    Args:
        token: ``temp_token`` from the request-code response.

    Returns:
        ``(challenge_id, email, access_code)``.

    Raises:
        jwt.PyJWTError: Missing, expired, mistyped, or bad signature.
    """
    payload = jwt.decode(
        token,
        settings.SECRET_KEY,
        algorithms=["HS256"],
        audience=CANDIDATE_OTP_AUDIENCE,
        options={"require": ["exp", "sub", "challenge_id"]},
    )
    if payload.get("typ") != CANDIDATE_OTP_TYPE:
        raise jwt.InvalidTokenError("wrong token type")
    return (
        UUID(str(payload["challenge_id"])),
        str(payload.get("email") or payload["sub"]),
        str(payload.get("access_code") or ""),
    )


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


async def _find_existing_login_candidate(
    db: AsyncSession, access_code: str, email: str
) -> Candidate | None:
    """Resolve an existing candidate for the access-code + email pair.

    Args:
        db: Async database session.
        access_code: Submitted package or per-candidate access code.
        email: Normalized candidate email.

    Returns:
        Matching non-deleted candidate, or ``None`` when open enrollment
        has not created a row yet / the pair does not resolve.
    """
    package = (
        await db.execute(
            select(Package).where(
                Package.access_code.in_((access_code, access_code.upper())),
                Package.is_active.is_(True),
            )
        )
    ).scalars().first()

    if package is None:
        invited = (
            await db.execute(
                select(Candidate).where(
                    func.lower(Candidate.access_code) == access_code.lower(),
                    Candidate.deleted_at.is_(None),
                )
            )
        ).scalars().first()
        if invited is None or invited.email.lower() != email:
            return None
        return invited

    return (
        await db.execute(
            select(Candidate).where(
                func.lower(Candidate.email) == email,
                Candidate.package_id == package.id,
                Candidate.deleted_at.is_(None),
            )
        )
    ).scalars().first()


async def _validate_login_target(
    db: AsyncSession, access_code: str, email: str
) -> None:
    """Ensure the access code + email pair could complete a candidate login.

    Mirrors the read-only half of ``CandidateService.login`` so codes are
    only emailed for pairs that can actually sign in, failing generically
    to avoid leaking which half was wrong.

    Args:
        db: Async database session.
        access_code: Submitted package or per-candidate access code.
        email: Normalized candidate email.

    Raises:
        CandidateOtpError: 400 when the pair cannot sign in.
        PackageNotOpenError / PackageClosedError: Outside the login window.
    """
    package = (
        await db.execute(
            select(Package).where(
                Package.access_code.in_((access_code, access_code.upper())),
                Package.is_active.is_(True),
            )
        )
    ).scalars().first()

    if package is None:
        invited = (
            await db.execute(
                select(Candidate).where(
                    func.lower(Candidate.access_code) == access_code.lower(),
                    Candidate.deleted_at.is_(None),
                )
            )
        ).scalars().first()
        if invited is None or invited.email.lower() != email:
            raise CandidateOtpError(400, _INVALID_TARGET)
        invited_package = (
            await db.execute(select(Package).where(Package.id == invited.package_id))
        ).scalars().first()
        await CandidateService._ensure_login_window(db, invited_package, invited)
        return

    candidate = (
        await db.execute(
            select(Candidate).where(
                func.lower(Candidate.email) == email,
                Candidate.package_id == package.id,
                Candidate.deleted_at.is_(None),
            )
        )
    ).scalars().first()
    if candidate is None and not getattr(package, "allow_open_enrollment", False):
        raise CandidateOtpError(400, _INVALID_TARGET)
    await CandidateService._ensure_login_window(db, package, candidate)


async def _is_locked(db: AsyncSession, email: str, now: datetime) -> bool:
    found = (
        await db.execute(
            select(CandidateLoginChallenge.id)
            .where(
                CandidateLoginChallenge.email == email,
                CandidateLoginChallenge.locked_until.is_not(None),
                CandidateLoginChallenge.locked_until > now,
            )
            .limit(1)
        )
    ).first()
    return found is not None


async def _recent_sends(db: AsyncSession, email: str, now: datetime) -> list[datetime]:
    window_start = now - SEND_WINDOW
    return list(
        (
            await db.execute(
                select(CandidateLoginChallenge.created_at).where(
                    CandidateLoginChallenge.email == email,
                    CandidateLoginChallenge.created_at >= window_start,
                )
            )
        ).scalars().all()
    )


async def _supersede_open(
    db: AsyncSession, email: str, now: datetime, *, keep_id: UUID | None = None
) -> None:
    query = select(CandidateLoginChallenge).where(
        CandidateLoginChallenge.email == email,
        CandidateLoginChallenge.consumed_at.is_(None),
    )
    if keep_id is not None:
        query = query.where(CandidateLoginChallenge.id != keep_id)
    rows = (await db.execute(query)).scalars().all()
    for row in rows:
        if row.locked_until is not None and _aware(row.locked_until) > now:
            continue
        row.consumed_at = now
        row.otp_hash = ""


async def _finalize_delivered(
    db: AsyncSession, email: str, now: datetime, challenge_id: UUID
) -> None:
    """Invalidate earlier open codes once the new one was delivered."""
    await _supersede_open(db, email, now, keep_id=challenge_id)
    await db.commit()


async def request_candidate_otp(
    db: AsyncSession,
    access_code: str,
    email: str,
    *,
    device_id: str | None = None,
    schedule: Schedule | None = None,
) -> CandidateOtpChallengeResponse:
    """Validate the target, store a code challenge, and email the code.

    Rejects with HTTP 409 before any email is sent when another device holds
    an active soft session for this candidate.

    Args:
        db: Async database session.
        access_code: Package or per-candidate access code.
        email: Candidate email (normalized here).
        device_id: Incoming ``X-Device-Id`` for the single-device lock check.
        schedule: ``BackgroundTasks.add_task``. When given, the email is sent
            after the response (see ``otp_delivery``); when None it is sent
            inline and a failure raises 503.

    Returns:
        ``otp_required`` plus a signed temp token.

    Raises:
        CandidateOtpError: 400 bad target, 429 lock or send cap, 503 mail down.
        HTTPException: 409 when another device holds an active session.
    """
    started = time.perf_counter()
    normalized_email = email.strip().lower()
    code_value = access_code.strip()
    await _validate_login_target(db, code_value, normalized_email)

    existing = await _find_existing_login_candidate(db, code_value, normalized_email)
    if existing is not None:
        enforce_device_login(existing, device_id)
        # R1: do not email a code that verify would refuse (assessment live
        # on another device).
        if await login_would_be_blocked(db, existing.id, device_id):
            raise HTTPException(status_code=409, detail=CONCURRENT_SESSION_DETAIL)
    validate_ms = elapsed_ms(started)

    if schedule is not None and not ses_configured():
        # Background delivery cannot report failure, so refuse up front.
        raise CandidateOtpError(503, _MAIL_FAILED)

    db_started = time.perf_counter()
    now = datetime.now(timezone.utc)
    # Serialize the send-cap check + insert per email, as in admin OTP.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(871424, hashtext(:key))"),
        {"key": normalized_email},
    )
    if await _is_locked(db, normalized_email, now):
        raise CandidateOtpError(429, _LOCKED)

    block = send_block_reason(
        await _recent_sends(db, normalized_email, now),
        now,
        cooldown=SEND_COOLDOWN,
    )
    if block is not None:
        reason, remaining = block
        if reason == "cooldown":
            raise CandidateOtpError(
                429, cooldown_message(remaining), retry_after=remaining
            )
        raise CandidateOtpError(429, _SEND_WINDOW_BLOCK)

    challenge_id = uuid4()
    otp = generate_otp()
    db.add(
        CandidateLoginChallenge(
            id=challenge_id,
            email=normalized_email,
            access_code=code_value,
            otp_hash=hash_otp(challenge_id, otp),
            expires_at=now + OTP_TTL,
            attempt_count=0,
            created_at=now,
        )
    )
    # Commit BEFORE calling SES: this ends the transaction, releases the
    # advisory lock, and returns the pooled connection, so a slow or
    # throttled SES cannot pin DB connections during a login burst. The
    # committed row also makes a concurrent request hit the send cooldown.
    try:
        await db.commit()
    except ProgrammingError:
        await db.rollback()
        raise

    db_ms = elapsed_ms(db_started)

    if schedule is not None:
        schedule(
            deliver_otp_in_background,
            portal="candidate",
            send=partial(send_candidate_otp_email, normalized_email, otp),
            on_success=partial(
                run_with_session, _finalize_delivered, normalized_email, now, challenge_id
            ),
            on_failure=partial(
                run_with_session, discard_challenge, CandidateLoginChallenge, challenge_id
            ),
        )
        log_send_timing(
            "candidate",
            mode="background",
            validate_ms=validate_ms,
            db_ms=db_ms,
            total_ms=elapsed_ms(started),
        )
    else:
        send_started = time.perf_counter()
        try:
            await send_candidate_otp_email(normalized_email, otp)
        except Exception as exc:
            logger.error(
                "candidate_otp_delivery_failed",
                extra={
                    "event": "candidate_otp_delivery_failed",
                    "error_type": type(exc).__name__,
                },
            )
            # Undo the unsent challenge so it neither works nor counts toward
            # the send cap / cooldown (same outcome as the old rollback).
            await discard_challenge(db, CandidateLoginChallenge, challenge_id)
            raise CandidateOtpError(503, _MAIL_FAILED) from exc
        send_ms = elapsed_ms(send_started)
        # Only invalidate earlier codes once the new one is delivered.
        await _finalize_delivered(db, normalized_email, now, challenge_id)
        log_send_timing(
            "candidate",
            mode="inline",
            validate_ms=validate_ms,
            db_ms=db_ms,
            send_ms=send_ms,
            total_ms=elapsed_ms(started),
        )

    logger.info(
        "candidate_otp_issued",
        extra={"event": "candidate_otp_issued", "email": normalized_email},
    )
    return CandidateOtpChallengeResponse(
        status="otp_required",
        temp_token=issue_candidate_otp_token(challenge_id, normalized_email, code_value),
    )


async def verify_candidate_challenge(
    db: AsyncSession,
    *,
    temp_token: str,
    otp_code: str,
    email: str,
    access_code: str,
) -> None:
    """Consume a challenge when the submitted code matches.

    Args:
        db: Async database session.
        temp_token: Signed token from ``request_candidate_otp``.
        otp_code: Six-digit code from the email.
        email: Email submitted in the login payload.
        access_code: Access code submitted in the login payload.

    Raises:
        CandidateOtpError: 401 bad session/code, 429 locked.
    """
    try:
        challenge_id, token_email, token_code = decode_candidate_otp_token(temp_token)
    except jwt.PyJWTError as exc:
        raise CandidateOtpError(401, _INVALID_SESSION) from exc

    if token_email.strip().lower() != email.strip().lower() or (
        token_code and token_code.strip().lower() != access_code.strip().lower()
    ):
        raise CandidateOtpError(401, _INVALID_SESSION)

    row = (
        await db.execute(
            select(CandidateLoginChallenge)
            .where(CandidateLoginChallenge.id == challenge_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None or row.email != token_email.strip().lower():
        raise CandidateOtpError(401, _INVALID_SESSION)

    verdict = apply_otp_attempt(row, otp_code, datetime.now(timezone.utc))
    await db.commit()

    if verdict == "accepted":
        logger.info(
            "candidate_otp_verified",
            extra={"event": "candidate_otp_verified", "email": row.email},
        )
        return
    if verdict == "locked":
        logger.warning(
            "candidate_otp_locked",
            extra={
                "event": "candidate_otp_locked",
                "email": row.email,
                "attempt_count": int(row.attempt_count),
            },
        )
        raise CandidateOtpError(429, _LOCKED)
    logger.info(
        "candidate_otp_rejected",
        extra={
            "event": "candidate_otp_rejected",
            "email": row.email,
            "attempt_count": int(row.attempt_count),
        },
    )
    raise CandidateOtpError(401, _INVALID_CODE)
