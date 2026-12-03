"""Candidate OTP authentication: SES code send + verify (no Supabase OTP)."""
from typing import NoReturn
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import issue_candidate_token
from app.database import get_db
from app.exceptions import PackageClosedError, PackageNotOpenError
from app.schemas.candidate import (
    CandidateAuthOtpSendRequest,
    CandidateAuthOtpVerifyRequest,
    CandidateOtpChallengeResponse,
    CandidateResponse,
)
from app.security import (
    candidate_otp_email_limiter,
    candidate_otp_limiter,
    candidate_otp_verify_limiter,
    enforce_rate_limit,
    login_limiter,
)
from app.services.admin_otp import LOCKOUT_MINUTES
from app.services.candidate_otp import (
    CandidateOtpError,
    request_candidate_otp,
    verify_candidate_challenge,
)
from app.services.candidate_service import CandidateService
from app.services.candidate_session_lock import claim_device_session
from app.services.candidate_sessions import ConcurrentSessionError, open_session
from app.services.session_log import LOGIN, device_headers, record_session_event

logger = logging.getLogger("app.candidate_auth")

router = APIRouter()


def _raise_package_window(exc: Exception) -> NoReturn:
    """Map package login-window failures to the candidate-facing 403 shape."""
    if isinstance(exc, (PackageNotOpenError, PackageClosedError)):
        raise HTTPException(
            status_code=403, detail={"code": exc.code, "message": exc.detail}
        ) from exc
    raise exc


def _otp_http(exc: CandidateOtpError) -> HTTPException:
    """Map OTP service errors to HTTP; attach Retry-After on 429 lockouts."""
    headers = None
    if exc.status_code == 429:
        retry_after = getattr(exc, "retry_after", None) or int(LOCKOUT_MINUTES) * 60
        headers = {"Retry-After": str(max(1, int(retry_after)))}
        logger.warning(
            "candidate_auth_blocked",
            extra={"event": "candidate_auth_blocked", "detail": exc.detail},
        )
    return HTTPException(status_code=exc.status_code, detail=exc.detail, headers=headers)


@router.post("/otp/send", response_model=CandidateOtpChallengeResponse)
async def send_candidate_otp(
    body: CandidateAuthOtpSendRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
):
    """Email a one-time code for the submitted access code + identity.

    Every gate (rate limits, send cap, cooldown, device lock) runs and the
    challenge is committed before responding; the SES send itself runs after
    the response so a slow mailer never holds the sign-in form.

    Names are validated here for contract parity with verify; the challenge
    itself binds only email + access code (via the signed temp token), and
    names are re-submitted at verify where the candidate row is written.

    Args:
        body: Candidate email, access code, and display names.
        request: Incoming request (rate-limited per IP).
        background_tasks: Deferred OTP email delivery.
        db: Async database session.

    Returns:
        ``otp_required`` plus the temp token required at verify.
    """
    enforce_rate_limit(candidate_otp_limiter, request, "candidate_otp_send")
    # Per-recipient cap so rotating IPs cannot email-bomb one address.
    candidate_otp_email_limiter.check(
        f"candidate_otp_send:email:{str(body.email).strip().lower()}"
    )
    device_id, _browser = device_headers(request)
    try:
        return await request_candidate_otp(
            db,
            body.access_code,
            str(body.email),
            device_id=device_id,
            schedule=background_tasks.add_task,
        )
    except CandidateOtpError as exc:
        raise _otp_http(exc) from exc
    except (PackageNotOpenError, PackageClosedError) as exc:
        _raise_package_window(exc)


@router.post("/otp/verify", response_model=CandidateResponse)
async def verify_candidate_otp(
    body: CandidateAuthOtpVerifyRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Verify an OTP challenge and return the candidate session directly.

    Consumes the challenge, creates or loads the candidate, and mints the
    candidate JWT — there is no separate login exchange. Invite emails are
    sent only via explicit HR/ops invite endpoints (not on first login).

    Args:
        body: Candidate identity, temp token, and six-digit code.
        request: Incoming request (rate-limited per IP).
        db: Async database session.

    Returns:
        Candidate record with a freshly minted candidate token.
    """
    enforce_rate_limit(login_limiter, request, "candidate_login")
    enforce_rate_limit(candidate_otp_verify_limiter, request, "candidate_otp_verify")
    try:
        await verify_candidate_challenge(
            db,
            temp_token=body.temp_token,
            otp_code=body.otp_code,
            email=str(body.email),
            access_code=body.access_code,
        )
    except CandidateOtpError as exc:
        raise _otp_http(exc) from exc
    try:
        candidate, is_new = await CandidateService.login(db, body)
    except (PackageNotOpenError, PackageClosedError) as exc:
        _raise_package_window(exc)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    device_id, _browser = device_headers(request)
    # Strict single-device rule: refuses (and audits) a second device while
    # the current session is live; otherwise supersedes the stale session.
    try:
        portal_session = await open_session(db, candidate, request)
    except ConcurrentSessionError as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc
    claim_device_session(candidate, device_id)
    await db.commit()
    await db.refresh(candidate)
    candidate.token = issue_candidate_token(candidate, portal_session.id)
    await record_session_event(
        db,
        corporate_id=candidate.corporate_id,
        candidate_id=candidate.id,
        event_type=LOGIN,
        occurred_at=portal_session.logged_in_at,
        session_id=portal_session.id,
        request=request,
        commit=True,
    )
    logger.info(
        "candidate_login",
        extra={
            "event": "candidate_login",
            "request_id": getattr(request.state, "request_id", None),
            "candidate_id": str(candidate.id),
            "package_id": str(candidate.package_id),
            "is_new": is_new,
        },
    )
    return candidate
