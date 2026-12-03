"""Out-of-band OTP email delivery shared by the candidate, HR and admin flows.

The send routes commit the challenge (and every security gate: rate limits,
send cap, cooldown, lockout, device lock) before responding, then hand the
SES call to FastAPI ``BackgroundTasks``. The browser gets its temp token as
soon as the row is committed instead of waiting on SES (connect/read
timeouts and retries can add many seconds).

After the response, ``deliver_otp_in_background`` sends with a hard deadline,
then either finalizes the challenge (supersedes older codes) or discards it so
an undelivered code neither works nor counts toward the send cap. It never
raises: a background task has nobody to report to except the logs.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable

logger = logging.getLogger("app.otp_delivery")

#: Upper bound on one background send. SES client limits already cap a call
#: near 13s; this guards against anything else (threadpool starvation, DNS).
OTP_DELIVERY_DEADLINE_S = 15.0

#: ``BackgroundTasks.add_task``-compatible scheduler: ``schedule(func, *a, **kw)``.
Schedule = Callable[..., Any]
AsyncThunk = Callable[[], Awaitable[Any]]


def elapsed_ms(started: float) -> int:
    """Milliseconds since a ``time.perf_counter()`` reading."""
    return int((time.perf_counter() - started) * 1000)


async def run_with_session(fn: Callable[..., Awaitable[Any]], *args: Any) -> Any:
    """Run ``fn(session, *args)`` in a fresh DB session.

    Background tasks run after the request's session is closed, so they need
    their own.
    """
    from app.database import SessionLocal  # lazy: keeps engine import out of tests

    async with SessionLocal() as session:
        return await fn(session, *args)


async def deliver_otp_in_background(
    *,
    portal: str,
    send: AsyncThunk,
    on_success: AsyncThunk,
    on_failure: AsyncThunk,
    deadline_s: float = OTP_DELIVERY_DEADLINE_S,
) -> bool:
    """Send one OTP email, then finalize or discard its challenge.

    Args:
        portal: ``candidate`` / ``hr`` / ``admin`` (log field only).
        send: Performs the SES send; raises on failure.
        on_success: Runs after a successful send (e.g. supersede old codes).
        on_failure: Runs after a failed or timed-out send (discard challenge).
        deadline_s: Hard limit on the send.

    Returns:
        True when the email was sent.
    """
    started = time.perf_counter()
    try:
        await asyncio.wait_for(send(), timeout=deadline_s)
    except Exception as exc:  # noqa: BLE001 - includes TimeoutError
        logger.error(
            "otp_delivery_failed",
            extra={
                "event": "otp_delivery_failed",
                "portal": portal,
                "error_type": type(exc).__name__,
                "delivery_ms": elapsed_ms(started),
            },
        )
        try:
            await on_failure()
        except Exception:  # noqa: BLE001
            logger.warning(
                "otp_delivery_cleanup_failed",
                exc_info=True,
                extra={"event": "otp_delivery_cleanup_failed", "portal": portal},
            )
        return False

    delivery_ms = elapsed_ms(started)
    try:
        await on_success()
    except Exception:  # noqa: BLE001
        logger.warning(
            "otp_delivery_finalize_failed",
            exc_info=True,
            extra={"event": "otp_delivery_finalize_failed", "portal": portal},
        )
    logger.info(
        "otp_delivered",
        extra={"event": "otp_delivered", "portal": portal, "delivery_ms": delivery_ms},
    )
    return True


def log_send_timing(portal: str, *, mode: str, **phases_ms: int) -> None:
    """One structured line per OTP send request (no email, no code)."""
    logger.info(
        "otp_send_timing",
        extra={"event": "otp_send_timing", "portal": portal, "mode": mode, **phases_ms},
    )
