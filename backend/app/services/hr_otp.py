"""HR/client email OTP: inbox proof, one-time code, then a backend client JWT.

Mirrors the candidate OTP discipline for the HR & Client Portal: the code
is never stored (HMAC-SHA256 keyed by SECRET_KEY and bound to the
challenge), five wrong codes lock the sign-in for a configurable window, and a new
request supersedes any open code subject to a per-user send cap. No
Supabase Auth email or session is involved; the email -> ``hr_users``
mapping is resolved server-side and the session minted at verify is the
backend ``client_hr`` JWT (``issue_client_token``).
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from functools import partial
from uuid import UUID, uuid4

import jwt
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.auth import is_ops_role, issue_client_token
from app.config import settings
from app.models.corporate import Corporate
from app.models.hr_login_challenge import HrLoginChallenge
from app.models.hr_user import HRUser
from app.schemas.client_package import ClientCorporate
from app.schemas.hr_auth import HrOtpChallengeResponse, HrProfile, HrTokenResponse
from app.services.admin_otp import (
    discard_challenge,
    OTP_TTL,
    apply_otp_attempt,
    cooldown_message,
    generate_otp,
    hash_otp,
    locked_message,
)
from app.services.email import clean_recipient_email, send_hr_otp_email, ses_configured
from app.services.otp_delivery import (
    Schedule,
    deliver_otp_in_background,
    elapsed_ms,
    log_send_timing,
    run_with_session,
)
from app.services.hr_membership import hr_display_name, upsert_hr_membership
from app.services.supabase_admin import (
    SupabaseAdminError,
    ensure_auth_user,
    find_auth_user_id_by_email,
)

logger = logging.getLogger("app.hr_otp")

HR_OTP_AUDIENCE = "mindq-hr-otp"
HR_OTP_TYPE = "hr_otp"
# HR client-portal send policy: a short anti-double-click gap between sends,
# up to MAX_SENDS_PER_BURST codes, then a SEND_BLOCK pause measured from the
# last send. A burst ends once SEND_BLOCK passes with no new send.
SEND_COOLDOWN = timedelta(seconds=30)
MAX_SENDS_PER_BURST = 3
SEND_BLOCK = timedelta(minutes=5)
# Look-back for burst detection. Generous so a burst is not cut off at the
# window edge (rows per user per hour are capped at a handful by the policy).
_BURST_LOOKBACK = timedelta(hours=1)

_INVALID_TARGET = "This email is not registered for the client portal"
_NOT_HR = "Operations accounts must use the admin portal"
_NO_COMPANY = "Company not found"
_INVALID_CODE = "Invalid or expired verification code"
_INVALID_SESSION = "Invalid or expired verification session"
_LOCKED = locked_message()
_MAIL_FAILED = "Could not send the verification email. Try again."
_AUTH_DOWN = "Authentication service is unavailable"


class HrOtpError(Exception):
    """Mapped to an HTTP error by the HR auth routes. Detail is client-safe."""

    def __init__(
        self, status_code: int, detail: str, retry_after: int | None = None
    ) -> None:
        super().__init__(detail)
        self.retry_after = retry_after
        self.status_code = status_code
        self.detail = detail


def issue_hr_otp_token(challenge_id: UUID, user_id: UUID, email: str) -> str:
    """Sign a five-minute token that only the HR verify route accepts.

    Args:
        challenge_id: Row that holds the HMAC.
        user_id: HR user the code was issued for.
        email: Normalized email the code was sent to.

    Returns:
        HS256 JWT. Audience and type are not those of a client session.
    """
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "challenge_id": str(challenge_id),
        "email": email,
        "typ": HR_OTP_TYPE,
        "aud": HR_OTP_AUDIENCE,
        "iat": now,
        "exp": now + OTP_TTL,
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm="HS256")


def decode_hr_otp_token(token: str) -> tuple[UUID, UUID, str]:
    """Verify a temp token and return its challenge, user, and email.

    Args:
        token: ``temp_token`` from the request-code response.

    Returns:
        ``(challenge_id, user_id, email)``.

    Raises:
        jwt.PyJWTError: Missing, expired, mistyped, or bad signature.
    """
    payload = jwt.decode(
        token,
        settings.SECRET_KEY,
        algorithms=["HS256"],
        audience=HR_OTP_AUDIENCE,
        options={"require": ["exp", "sub", "challenge_id"]},
    )
    if payload.get("typ") != HR_OTP_TYPE:
        raise jwt.InvalidTokenError("wrong token type")
    return (
        UUID(str(payload["challenge_id"])),
        UUID(str(payload["sub"])),
        str(payload.get("email") or ""),
    )


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _assert_company_access(corporate: Corporate, email: str) -> None:
    """Require an active company whose HR whitelist contains ``email``.

    Accepts the login email when it matches ``contact_email`` or appears in
    ``allowed_hr_emails`` (both compared case-insensitively after strip).

    Args:
        corporate: Tenant the membership points at.
        email: Normalized login email.

    Raises:
        HrOtpError: 403 with the generic unregistered detail (no tenant leak).
    """
    if corporate.is_active is False:
        raise HrOtpError(403, _INVALID_TARGET)
    contact = (corporate.contact_email or "").strip().lower()
    allowed = {str(entry).strip().lower() for entry in (corporate.allowed_hr_emails or [])}
    if email != contact and email not in allowed:
        raise HrOtpError(403, _INVALID_TARGET)


async def _find_corporate_by_hr_email(
    db: AsyncSession, email: str
) -> Corporate | None:
    """Return the active company that lists ``email`` as contact or allowed HR.

    Args:
        db: Async database session.
        email: Normalized login email.

    Returns:
        Matching ``Corporate``, or None when no active tenant whitelists the email.
    """
    corporates = (
        await db.execute(select(Corporate).where(Corporate.is_active.is_(True)))
    ).scalars().all()
    for corporate in corporates:
        contact = (corporate.contact_email or "").strip().lower()
        allowed = {
            str(entry).strip().lower() for entry in (corporate.allowed_hr_emails or [])
        }
        if email == contact or email in allowed:
            return corporate
    return None


async def _provision_whitelisted_hr(
    db: AsyncSession,
    email: str,
    *,
    existing_user_id: UUID | None = None,
) -> tuple[HRUser, Corporate] | None:
    """Create Auth + ``hr_users`` for a whitelist-only email (admin-added, not invited).

    Args:
        db: Async database session.
        email: Normalized login email.
        existing_user_id: Auth user id when the account already exists.

    Returns:
        ``(membership, corporate)`` when the email is on an active company whitelist;
        None when it is not registered to any company.

    Raises:
        HrOtpError: 503 when Auth Admin cannot create/resolve the user.
    """
    corporate = await _find_corporate_by_hr_email(db, email)
    if corporate is None:
        return None
    try:
        user_id = existing_user_id or await run_in_threadpool(ensure_auth_user, email)
    except SupabaseAdminError as exc:
        raise HrOtpError(503, _AUTH_DOWN) from exc

    await upsert_hr_membership(
        db,
        user_id=user_id,
        corporate_id=corporate.id,
        full_name=hr_display_name(email),
    )
    await db.flush()
    membership = (
        await db.execute(select(HRUser).where(HRUser.user_id == user_id))
    ).scalar_one_or_none()
    if membership is None:
        return None
    return membership, corporate


async def _resolve_membership(
    db: AsyncSession, email: str
) -> tuple[HRUser, Corporate]:
    """Map a login email to its non-ops ``hr_users`` row and tenant.

    Whitelisted emails added from admin (``contact_email`` / ``allowed_hr_emails``)
    but not yet invited are auto-provisioned into Auth + ``hr_users`` on first OTP
    request so portal login matches the admin whitelist.

    Args:
        db: Async database session.
        email: Cleaned, normalized login email.

    Returns:
        ``(membership, corporate)`` for a user who can complete HR login.

    Raises:
        HrOtpError: 403 unregistered / ops account / missing tenant,
            503 when the Auth Admin resolver is unavailable.
    """
    try:
        user_id = await run_in_threadpool(find_auth_user_id_by_email, email)
    except SupabaseAdminError as exc:
        raise HrOtpError(503, _AUTH_DOWN) from exc
    if user_id is None:
        provisioned = await _provision_whitelisted_hr(db, email)
        if provisioned is None:
            raise HrOtpError(403, _INVALID_TARGET)
        membership, corporate = provisioned
        if is_ops_role(membership.role):
            raise HrOtpError(403, _NOT_HR)
        _assert_company_access(corporate, email)
        return membership, corporate

    membership = (
        await db.execute(select(HRUser).where(HRUser.user_id == user_id))
    ).scalar_one_or_none()
    if membership is None:
        provisioned = await _provision_whitelisted_hr(
            db, email, existing_user_id=user_id
        )
        if provisioned is None:
            raise HrOtpError(403, _INVALID_TARGET)
        membership, corporate = provisioned
        if is_ops_role(membership.role):
            raise HrOtpError(403, _NOT_HR)
        _assert_company_access(corporate, email)
        return membership, corporate
    if is_ops_role(membership.role):
        raise HrOtpError(403, _NOT_HR)

    corporate = (
        await db.execute(select(Corporate).where(Corporate.id == membership.corporate_id))
    ).scalar_one_or_none()
    if corporate is None:
        provisioned = await _provision_whitelisted_hr(
            db, email, existing_user_id=user_id
        )
        if provisioned is None:
            raise HrOtpError(403, _NO_COMPANY)
        membership, corporate = provisioned
        if is_ops_role(membership.role):
            raise HrOtpError(403, _NOT_HR)
        _assert_company_access(corporate, email)
        return membership, corporate

    try:
        _assert_company_access(corporate, email)
    except HrOtpError as access_exc:
        # Stale hr_users rows often point at a deactivated tenant while the same
        # email remains on an active company's whitelist (admin re-home without
        # Invite HR). Re-bind before treating the login as unregistered.
        provisioned = await _provision_whitelisted_hr(
            db, email, existing_user_id=user_id
        )
        if provisioned is None:
            logger.info(
                "hr_otp_rejected",
                extra={
                    "event": "hr_otp_rejected",
                    "reason": "inactive_or_whitelist",
                    "email_domain": email.split("@")[-1] if "@" in email else "",
                },
            )
            raise access_exc
        membership, corporate = provisioned
        if is_ops_role(membership.role):
            raise HrOtpError(403, _NOT_HR)
        _assert_company_access(corporate, email)
        return membership, corporate

    return membership, corporate


async def _is_locked(db: AsyncSession, user_id: UUID, now: datetime) -> bool:
    found = (
        await db.execute(
            select(HrLoginChallenge.id)
            .where(
                HrLoginChallenge.user_id == user_id,
                HrLoginChallenge.locked_until.is_not(None),
                HrLoginChallenge.locked_until > now,
            )
            .limit(1)
        )
    ).first()
    return found is not None


def send_block_message(remaining_seconds: int) -> str:
    """Client-safe detail for the post-burst send block.

    Args:
        remaining_seconds: Whole seconds until another send is allowed.

    Returns:
        Message telling the user how many minutes to wait.
    """
    minutes = max(1, -(-int(remaining_seconds) // 60))
    unit = "minute" if minutes == 1 else "minutes"
    return (
        f"You have requested {MAX_SENDS_PER_BURST} verification codes. "
        f"Please wait {minutes} {unit} before requesting another code."
    )


def hr_send_block(
    created_ats: list[datetime], now: datetime
) -> tuple[str, int] | None:
    """Decide whether another HR code email may be sent.

    Sends form a burst while consecutive sends are less than ``SEND_BLOCK``
    apart. Within a burst, sends must be ``SEND_COOLDOWN`` apart; after
    ``MAX_SENDS_PER_BURST`` sends, further sends wait ``SEND_BLOCK`` from
    the latest one.

    Args:
        created_ats: Recent challenge creation times for this user.
        now: Current UTC time.

    Returns:
        ``("cooldown", seconds)`` or ``("blocked", seconds)`` when the send
        must be refused, else None.
    """
    if not created_ats:
        return None
    sends = sorted(_aware(ts) for ts in created_ats)
    latest = sends[-1]
    since_latest = now - latest
    if since_latest >= SEND_BLOCK:
        return None  # previous burst is over

    # Walk oldest → newest. A send starts a new burst when it follows a quiet
    # gap of SEND_BLOCK, or when the previous burst already hit the cap (it
    # was only allowed because the block elapsed).
    burst = 0
    prev: datetime | None = None
    for ts in sends:
        if prev is None or ts - prev >= SEND_BLOCK or burst >= MAX_SENDS_PER_BURST:
            burst = 1
        else:
            burst += 1
        prev = ts

    if burst >= MAX_SENDS_PER_BURST:
        return ("blocked", max(1, int((SEND_BLOCK - since_latest).total_seconds())))
    if since_latest < SEND_COOLDOWN:
        return ("cooldown", max(1, int((SEND_COOLDOWN - since_latest).total_seconds())))
    return None


async def _recent_sends(db: AsyncSession, user_id: UUID, now: datetime) -> list[datetime]:
    window_start = now - _BURST_LOOKBACK
    return list(
        (
            await db.execute(
                select(HrLoginChallenge.created_at).where(
                    HrLoginChallenge.user_id == user_id,
                    HrLoginChallenge.created_at >= window_start,
                )
            )
        ).scalars().all()
    )


async def _supersede_open(
    db: AsyncSession, user_id: UUID, now: datetime, *, keep_id: UUID | None = None
) -> None:
    query = select(HrLoginChallenge).where(
        HrLoginChallenge.user_id == user_id,
        HrLoginChallenge.consumed_at.is_(None),
    )
    if keep_id is not None:
        query = query.where(HrLoginChallenge.id != keep_id)
    rows = (await db.execute(query)).scalars().all()
    for row in rows:
        if row.locked_until is not None and _aware(row.locked_until) > now:
            continue
        row.consumed_at = now
        row.otp_hash = ""


async def _finalize_delivered(
    db: AsyncSession, user_id: UUID, now: datetime, challenge_id: UUID
) -> None:
    """Resend invalidates every earlier unused code, once the new one is sent."""
    await _supersede_open(db, user_id, now, keep_id=challenge_id)
    await db.commit()


async def request_hr_otp(
    db: AsyncSession, email: str, *, schedule: Schedule | None = None
) -> HrOtpChallengeResponse:
    """Validate the HR user, store a code challenge, and email the code via SES.

    Args:
        db: Async database session.
        email: Corporate email (cleaned and normalized here).
        schedule: ``BackgroundTasks.add_task``. When given, the email is sent
            after the response (see ``otp_delivery``); when None it is sent
            inline and a failure raises 503.

    Returns:
        ``otp_required`` plus a signed temp token.

    Raises:
        HrOtpError: 400 unusable email, 403 unregistered/ops, 429 lock or
            send cap, 503 mail or identity resolver down.
    """
    started = time.perf_counter()
    normalized_email = clean_recipient_email(email).lower()
    if not normalized_email or "@" not in normalized_email:
        raise HrOtpError(400, _INVALID_TARGET)
    membership, _corporate = await _resolve_membership(db, normalized_email)
    validate_ms = elapsed_ms(started)

    if schedule is not None and not ses_configured():
        # Background delivery cannot report failure, so refuse up front.
        raise HrOtpError(503, _MAIL_FAILED)

    db_started = time.perf_counter()
    now = datetime.now(timezone.utc)
    # Serialize the send-cap check + insert per user, as in admin/candidate OTP.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(871425, hashtext(:key))"),
        {"key": str(membership.user_id)},
    )
    if await _is_locked(db, membership.user_id, now):
        raise HrOtpError(429, _LOCKED)

    block = hr_send_block(await _recent_sends(db, membership.user_id, now), now)
    if block is not None:
        reason, remaining = block
        detail = (
            cooldown_message(remaining)
            if reason == "cooldown"
            else send_block_message(remaining)
        )
        raise HrOtpError(429, detail, retry_after=remaining)

    challenge_id = uuid4()
    otp = generate_otp()
    db.add(
        HrLoginChallenge(
            id=challenge_id,
            user_id=membership.user_id,
            email=normalized_email,
            otp_hash=hash_otp(challenge_id, otp),
            expires_at=now + OTP_TTL,
            attempt_count=0,
            created_at=now,
        )
    )
    # Commit BEFORE calling SES so the advisory lock and pooled connection
    # are released while the email is in flight (see candidate_otp).
    try:
        await db.commit()
    except ProgrammingError:
        await db.rollback()
        raise

    db_ms = elapsed_ms(db_started)

    if schedule is not None:
        schedule(
            deliver_otp_in_background,
            portal="hr",
            send=partial(send_hr_otp_email, normalized_email, otp),
            on_success=partial(
                run_with_session, _finalize_delivered, membership.user_id, now, challenge_id
            ),
            on_failure=partial(
                run_with_session, discard_challenge, HrLoginChallenge, challenge_id
            ),
        )
        log_send_timing(
            "hr",
            mode="background",
            validate_ms=validate_ms,
            db_ms=db_ms,
            total_ms=elapsed_ms(started),
        )
    else:
        send_started = time.perf_counter()
        try:
            await send_hr_otp_email(normalized_email, otp)
        except Exception as exc:
            logger.error(
                "hr_otp_delivery_failed",
                extra={"event": "hr_otp_delivery_failed", "error_type": type(exc).__name__},
            )
            # Unsent code: remove it so it neither works nor counts toward the
            # 3-send burst / cooldown.
            await discard_challenge(db, HrLoginChallenge, challenge_id)
            raise HrOtpError(503, _MAIL_FAILED) from exc
        send_ms = elapsed_ms(send_started)
        await _finalize_delivered(db, membership.user_id, now, challenge_id)
        log_send_timing(
            "hr",
            mode="inline",
            validate_ms=validate_ms,
            db_ms=db_ms,
            send_ms=send_ms,
            total_ms=elapsed_ms(started),
        )

    logger.info(
        "hr_otp_issued",
        extra={"event": "hr_otp_issued", "user_id": str(membership.user_id)},
    )
    return HrOtpChallengeResponse(
        status="otp_required",
        temp_token=issue_hr_otp_token(challenge_id, membership.user_id, normalized_email),
    )


async def verify_hr_challenge(
    db: AsyncSession,
    *,
    temp_token: str,
    otp_code: str,
    email: str,
) -> HrTokenResponse:
    """Consume a challenge when the submitted code matches and mint the session.

    Args:
        db: Async database session.
        temp_token: Signed token from ``request_hr_otp``.
        otp_code: Six-digit code from the email.
        email: Email submitted in the login payload.

    Returns:
        Backend ``client_hr`` JWT, tenant branding, and the HR profile.

    Raises:
        HrOtpError: 401 bad session/code, 403 membership revoked or ops,
            429 locked.
    """
    try:
        challenge_id, user_id, token_email = decode_hr_otp_token(temp_token)
    except jwt.PyJWTError as exc:
        raise HrOtpError(401, _INVALID_SESSION) from exc

    normalized_email = clean_recipient_email(email).lower()
    if token_email.strip().lower() != normalized_email:
        raise HrOtpError(401, _INVALID_SESSION)

    row = (
        await db.execute(
            select(HrLoginChallenge)
            .where(HrLoginChallenge.id == challenge_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None or row.user_id != user_id or row.email != token_email.strip().lower():
        raise HrOtpError(401, _INVALID_SESSION)

    now = datetime.now(timezone.utc)
    membership = (
        await db.execute(select(HRUser).where(HRUser.user_id == user_id))
    ).scalar_one_or_none()
    if membership is None or is_ops_role(membership.role):
        row.consumed_at = now
        row.otp_hash = ""
        await db.commit()
        raise HrOtpError(403, _NOT_HR if membership is not None else _INVALID_TARGET)

    corporate = (
        await db.execute(select(Corporate).where(Corporate.id == membership.corporate_id))
    ).scalar_one_or_none()
    if corporate is None:
        row.consumed_at = now
        row.otp_hash = ""
        await db.commit()
        raise HrOtpError(403, _NO_COMPANY)
    try:
        _assert_company_access(corporate, normalized_email)
    except HrOtpError:
        row.consumed_at = now
        row.otp_hash = ""
        await db.commit()
        raise

    verdict = apply_otp_attempt(row, otp_code, now)
    await db.commit()

    if verdict == "accepted":
        token, expires_in = issue_client_token(user_id, corporate.id, row.email)
        logger.info(
            "hr_otp_verified",
            extra={"event": "hr_otp_verified", "user_id": str(user_id)},
        )
        return HrTokenResponse(
            access_token=token,
            expires_in=expires_in,
            corporate=ClientCorporate(
                id=corporate.id, name=corporate.name, logo_url=corporate.logo_url
            ),
            user=HrProfile(
                id=membership.user_id,
                email=row.email,
                full_name=membership.full_name,
                role=membership.role,
                corporate_id=membership.corporate_id,
            ),
        )
    if verdict == "locked":
        logger.warning(
            "hr_otp_locked",
            extra={
                "event": "hr_otp_locked",
                "user_id": str(user_id),
                "attempt_count": int(row.attempt_count),
            },
        )
        raise HrOtpError(429, _LOCKED)
    logger.info(
        "hr_otp_rejected",
        extra={
            "event": "hr_otp_rejected",
            "user_id": str(user_id),
            "attempt_count": int(row.attempt_count),
        },
    )
    raise HrOtpError(401, _INVALID_CODE)
