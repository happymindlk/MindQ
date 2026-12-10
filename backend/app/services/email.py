"""Transactional email via AWS SES.

Provides a sync, BackgroundTasks-safe sender plus HTML templates for candidate
invite and HR completion notifications. Never raises to callers — failures are
logged and return None — unless ``raise_on_error`` is True.
"""
from __future__ import annotations

import functools
import html
import logging
import re
import threading
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from typing import Any
from urllib.parse import quote, urlparse

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request

from app.config import settings

# Matches admin Suite Builder + candidate portal (fixed offset; no DST).
_SRI_LANKA_TZ = timezone(timedelta(hours=5, minutes=30))
_SRI_LANKA_ZONE_LABEL = "Sri Lanka Time - GMT+5:30"
_ASSESSMENT_SUFFIX = "Assessment"


def format_deadline_timestamp(close_time: datetime | None) -> str:
    """Format a package close time for invite emails in Sri Lanka time.

    Admin Suite Builder stores deadlines as absolute UTC instants configured in
    Sri Lanka wall-clock time. Rendering in that same zone prevents the calendar
    day from shifting when a late-evening local deadline crosses a UTC midnight.

    Args:
        close_time: Assessment window end (timezone-aware preferred; naive as UTC).

    Returns:
        Human-readable deadline string, or ``No fixed deadline`` when unset.
    """
    if close_time is None:
        return "No fixed deadline"
    when = close_time
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    when = when.astimezone(_SRI_LANKA_TZ)
    # %d / %I are zero-padded; drop the padding for readability.
    stamp = when.strftime("%B %d, %Y at %I:%M %p").replace(" 0", " ")
    return f"{stamp} ({_SRI_LANKA_ZONE_LABEL})"


def format_package_label(title: str) -> str:
    """Normalize a package/role title for email copy.

    Ensures every reference ends with ``Assessment`` without doubling when the
    title already ends with ``Assessment``, ``Package``, or ``Assessment Package``.

    Args:
        title: Raw package or role title from the database.

    Returns:
        Display label suitable for subjects, headings, and body paragraphs.
    """
    cleaned = (title or "").strip()
    if not cleaned:
        return _ASSESSMENT_SUFFIX
    lower = cleaned.lower()
    while True:
        if lower.endswith("assessment package"):
            cleaned = cleaned[: -len("assessment package")].rstrip(" -–—:")
            lower = cleaned.lower()
            continue
        if lower.endswith("package"):
            cleaned = cleaned[:-7].rstrip(" -–—:")
            lower = cleaned.lower()
            continue
        if lower.endswith("assessment"):
            cleaned = cleaned[: -len("assessment")].rstrip(" -–—:")
            lower = cleaned.lower()
            continue
        break
    return f"{cleaned} {_ASSESSMENT_SUFFIX}" if cleaned else _ASSESSMENT_SUFFIX


logger = logging.getLogger("app.email")

PRODUCTION_FRONTEND_URL = "https://mindq.pages.dev"
DEFAULT_EMAIL_FROM = "MindQ <noreply@mindqtalent.com>"
_LOCALHOST_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1"})
_FROM_ANGLE = re.compile(r"<\s*([^>\s]+)\s*>")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def clean_recipient_email(value: object) -> str:
    """Extract a bare recipient address safe for SES ``ToAddresses``.

    Strips display names, angle brackets, surrounding quotes, and trailing
    whitespace/punctuation, e.g. ``"Pat <pat@example.com> "`` becomes
    ``pat@example.com``.

    Args:
        value: Raw recipient value in any shape.

    Returns:
        The bare email address, or ``""`` when none can be extracted.
    """
    if value is None:
        return ""
    raw = str(value).strip()
    if not raw:
        return ""
    _, parsed = parseaddr(raw)
    candidate = (parsed or raw).strip().strip("<>").strip().strip("\"'").rstrip(";,")
    match = _EMAIL_RE.search(candidate) or _EMAIL_RE.search(raw)
    if match:
        return match.group(0).rstrip(";,.")
    return candidate if "@" in candidate else ""


def _is_localhost_origin(origin: str) -> bool:
    """Return True when ``origin`` points at a loopback host."""
    parsed = urlparse(origin)
    host = (parsed.hostname or "").lower()
    return host in _LOCALHOST_HOSTS


def _is_trusted_origin(origin: str) -> bool:
    """True when ``origin`` is one of our allowed CORS origins."""
    try:
        from app.main import is_origin_allowed  # lazy: app.main imports routes
    except Exception:  # pragma: no cover - partial imports in odd test setups
        return False
    return is_origin_allowed(origin)


def resolve_frontend_origin(request: Request | None = None) -> str:
    """Public React app origin (no trailing slash).

    Priority: ``settings.FRONTEND_URL`` → ``PORTAL_URL`` → (outside
    production only) request ``Origin`` / ``Referer`` when it is one of our
    allowed CORS origins → production Pages URL. With
    ``ENVIRONMENT=production`` request headers are never used, so a crafted
    ``Origin`` cannot point invite emails at another site (P1-15).

    Args:
        request: Optional incoming request used for Origin / Referer fallback.

    Returns:
        Absolute origin such as ``https://mindq.pages.dev``.
    """
    explicit = (settings.FRONTEND_URL or "").rstrip("/")
    if explicit:
        return explicit

    portal = (settings.PORTAL_URL or "").rstrip("/")
    if portal:
        if portal.endswith("/portal"):
            return portal[: -len("/portal")]
        parsed_portal = urlparse(portal)
        if parsed_portal.scheme and parsed_portal.netloc:
            return f"{parsed_portal.scheme}://{parsed_portal.netloc}"

    if request is not None and not settings.is_production:
        origin = (request.headers.get("origin") or "").rstrip("/")
        if origin and not _is_localhost_origin(origin) and _is_trusted_origin(origin):
            return origin
        referer = (request.headers.get("referer") or "").strip()
        if referer:
            parsed = urlparse(referer)
            ref_origin = f"{parsed.scheme}://{parsed.netloc}"
            if (
                parsed.scheme
                and parsed.netloc
                and not _is_localhost_origin(ref_origin)
                and _is_trusted_origin(ref_origin)
            ):
                return ref_origin

    return PRODUCTION_FRONTEND_URL


def redact_access_code(code: str | None) -> str:
    """Mask a candidate/package access PIN for logs (keeps the last 2 chars).

    Args:
        code: Access code, or None.

    Returns:
        e.g. ``***-1`` for ``HM-ABCDEF-1``; ``***`` when too short to hint.
    """
    value = (code or "").strip()
    return f"***{value[-2:]}" if len(value) > 4 else "***"


def redact_link(link: str | None) -> str:
    """Strip the query string (which carries the access code) from a link.

    Args:
        link: Portal / invite URL.

    Returns:
        ``scheme://host/path`` with no query or fragment.
    """
    if not link:
        return ""
    parts = urlparse(link)
    return f"{parts.scheme}://{parts.netloc}{parts.path}" if parts.netloc else "<link>"


def frontend_origin(request: Request | None = None) -> str:
    """Public origin of the React app, without a trailing slash."""
    return resolve_frontend_origin(request)


def candidate_portal_link(access_code: str, *, origin: str | None = None) -> str:
    """Universal candidate link that pre-fills the access code on the portal login.

    Args:
        access_code: Package access code (doubles as the candidate PIN).
        origin: Optional absolute frontend origin; defaults to ``frontend_origin()``.

    Returns:
        Absolute URL ``{FRONTEND}/portal?code={access_code}``.
    """
    base = (origin or frontend_origin()).rstrip("/")
    return f"{base}/portal?code={quote(str(access_code))}"


def _assessment_invite_link(access_code: str, *, origin: str | None = None) -> str:
    """Candidate CTA: same portal URL as ``candidate_portal_link``.

    Kept as a named helper so invite/nudge call sites stay readable; always
    points at ``/portal?code=`` so email links match Client Portal copy-link.
    """
    return candidate_portal_link(access_code, origin=origin)


def _portal_link(access_code: str, *, origin: str | None = None) -> str:
    return candidate_portal_link(access_code, origin=origin)


def hr_portal_login_link(*, origin: str | None = None) -> str:
    """Absolute URL of the HR client portal login.

    Args:
        origin: Optional absolute frontend origin; defaults to ``frontend_origin()``.

    Returns:
        ``{FRONTEND}/client/login``.
    """
    base = (origin or frontend_origin()).rstrip("/")
    return f"{base}/client/login"


def hr_dashboard_link(*, origin: str | None = None) -> str:
    """Absolute URL of the HR client portal dashboard (candidate tracker).

    Args:
        origin: Optional absolute frontend origin; defaults to ``frontend_origin()``.

    Returns:
        ``{FRONTEND}/client/dashboard``.
    """
    base = (origin or frontend_origin()).rstrip("/")
    return f"{base}/client/dashboard"


def hr_candidate_report_link(candidate_id: object, *, origin: str | None = None) -> str:
    """Absolute URL of one candidate's report in the HR client portal.

    Signed-out HR users are sent to ``/client/login`` and returned here after
    sign-in (the client route keeps the requested path).

    Args:
        candidate_id: Candidate UUID (or its string form).
        origin: Optional absolute frontend origin; defaults to ``frontend_origin()``.

    Returns:
        ``{FRONTEND}/client/candidates/{candidate_id}``.
    """
    base = (origin or frontend_origin()).rstrip("/")
    return f"{base}/client/candidates/{quote(str(candidate_id))}"


# ---------------------------------------------------------------------------
# Light-theme email shell (white card on a light-gray wrapper, MindQ logo)
# ---------------------------------------------------------------------------

_HEADING_STYLE = "font-size:22px;margin:0 0 12px;color:#1F2937;"
_BODY_STYLE = "font-size:14px;line-height:1.55;color:#4B5563;"
_MUTED_STYLE = "font-size:12px;color:#6B7280;"
_BUTTON_STYLE = (
    "display:inline-block;padding:12px 20px;background:#7048E2;color:#FFFFFF;"
    "text-decoration:none;border-radius:8px;font-weight:700;font-size:14px;"
)
# Clean sans stack for codes, PINs and dates: email clients cannot load web
# fonts, so this falls through to the reader's system UI font. Single quotes
# only, because these strings sit inside style="..." attributes.
_NUMERIC_FONT = (
    "font-family:'Plus Jakarta Sans','Inter',-apple-system,BlinkMacSystemFont,"
    "'Segoe UI',Roboto,Helvetica,Arial,sans-serif;"
)
_TABULAR = "font-variant-numeric:tabular-nums;font-feature-settings:'tnum';"
_CODE_BOX_STYLE = (
    "margin:0 0 24px;padding:14px 16px;background:#F3F4F6;"
    "border:1px solid #E5E7EB;border-radius:10px;"
    f"{_NUMERIC_FONT}{_TABULAR}font-size:20px;font-weight:600;"
    "color:#1F2937;letter-spacing:0.08em;"
)


_SUITE_PILL_STYLE = (
    f"display:inline-block;{_NUMERIC_FONT}font-weight:600;color:#5B21B6;"
    "background-color:#F5F3FF;border:1px solid #DDD6FE;padding:3px 10px;"
    "border-radius:6px;line-height:1.5;white-space:normal;"
)


_SUITE_HEADING_STYLE = "font-weight:700;color:#5B21B6;"
"""Bold brand-purple suite name inside an email ``<h1>``.

Explicit weight so clients that reset heading weight still show the name in bold.
"""


def _suite_name_pill(name: str | None) -> str:
    """Render an assessment / suite name as a purple-tinted pill badge.

    Email-client safe (inline styles only) so HR and candidates spot the
    suite name at a glance.

    Args:
        name: Raw (unescaped) suite / package label. Blank falls back to
            ``Assessment`` so the pill is never empty.

    Returns:
        Escaped ``<span>`` HTML.
    """
    label = html.escape((name or "").strip() or _ASSESSMENT_SUFFIX)
    return f'<span style="{_SUITE_PILL_STYLE}">{label}</span>'


_EMAIL_COMPANY_FOOTER = (
    "MindQ (Pvt) Ltd<br>"
    "Level 35, West Tower, World Trade Center,<br>"
    "Colombo 01, Sri Lanka.<br><br>"
    "For support inquiries: "
    '<a href="mailto:support@mindqtalent.com" style="color:#60A5FA;text-decoration:underline;">'
    "support@mindqtalent.com</a>"
)


def _light_email_shell(body_html: str, *, origin: str | None = None) -> str:
    """Wrap ``body_html`` in the shared light-theme MindQ transactional shell.

    Args:
        body_html: Inner card content (already escaped by the caller).
        origin: Optional frontend origin for the logo URL; defaults to
            ``frontend_origin()``.

    Returns:
        Full HTML document with a centered MindQ logo, white content card, and
        company address footer. No newsletter/unsubscribe/Brevo marketing chrome.
    """
    base = (origin or frontend_origin()).rstrip("/")
    logo_url = html.escape(f"{base}/branding/logo-light.png")
    return f"""<!DOCTYPE html>
<html><body style="margin:0;padding:0;background:#F9FAFB;color:#1F2937;font-family:Segoe UI,Helvetica,Arial,sans-serif;">
  <div style="max-width:560px;margin:0 auto;padding:32px 20px;">
    <div style="text-align:center;padding:0 0 24px;">
      <img src="{logo_url}" alt="MindQ" width="120" style="display:inline-block;max-width:120px;width:120px;height:auto;border:0;outline:none;text-decoration:none;" />
    </div>
    <div style="background:#FFFFFF;border:1px solid #E5E7EB;border-radius:12px;padding:32px 28px;">
      {body_html}
    </div>
    <p style="margin:28px 0 0;text-align:center;font-size:11px;line-height:1.55;color:#9CA3AF;">
      {_EMAIL_COMPANY_FOOTER}
    </p>
  </div>
</body></html>"""


def _boto_timeouts():
    from botocore.config import Config

    # Short, explicit limits: boto3's defaults (60s connect + 60s read with
    # legacy retries) let one slow SES call hold a request for minutes.
    # Worst case here: 2 attempts x (2s connect + 4s read) plus backoff.
    return Config(
        connect_timeout=2,
        read_timeout=4,
        retries={"max_attempts": 2, "mode": "standard"},
    )


SES_CLIENT_CONFIG = _boto_timeouts()

# boto3 client construction loads service models and resolves endpoints
# (hundreds of ms, more on a cold worker) and is not thread-safe, while calls
# on a built client are. Build once per credential set and reuse.
_SES_CLIENT_LOCK = threading.Lock()
_SES_CLIENTS: dict[tuple[str, str, str], Any] = {}


def reset_ses_client_cache() -> None:
    """Drop cached SES clients (tests, credential rotation)."""
    with _SES_CLIENT_LOCK:
        _SES_CLIENTS.clear()


def _ses_client():
    """Return a cached boto3 SES client for the configured region + credentials."""
    region = (settings.AWS_REGION or "us-east-1").strip()
    key = (settings.AWS_ACCESS_KEY_ID or "").strip()
    secret = (settings.AWS_SECRET_ACCESS_KEY or "").strip()
    cache_key = (region, key, secret)
    with _SES_CLIENT_LOCK:
        client = _SES_CLIENTS.get(cache_key)
        if client is None:
            import boto3

            kwargs: dict[str, Any] = {"region_name": region}
            if key and secret:
                kwargs["aws_access_key_id"] = key
                kwargs["aws_secret_access_key"] = secret
            client = boto3.client("ses", config=SES_CLIENT_CONFIG, **kwargs)
            _SES_CLIENTS[cache_key] = client
        return client


def ses_configured() -> bool:
    """True when region and credentials are set, so SES sends can be attempted.

    OTP routes check this before issuing a challenge, so a missing mailer
    still fails the request (503) even when delivery runs in the background.
    """
    return bool(
        (getattr(settings, "AWS_REGION", "") or "").strip()
        and (getattr(settings, "AWS_ACCESS_KEY_ID", "") or "").strip()
        and (getattr(settings, "AWS_SECRET_ACCESS_KEY", "") or "").strip()
    )


def _source_address(from_addr: str | None) -> str:
    """Normalize ``Name <email>`` or bare email for SES ``Source``.

    Falls back to ``MindQ <noreply@mindqtalent.com>`` when unset or unusable.
    """
    raw = (from_addr or "").strip()
    if not raw:
        return DEFAULT_EMAIL_FROM
    if not clean_recipient_email(raw):
        return DEFAULT_EMAIL_FROM
    if _FROM_ANGLE.search(raw):
        return raw
    return clean_recipient_email(raw)


def _ses_error_hint(exc: BaseException) -> str:
    """Human-readable hint for common SES sandbox / identity failures."""
    text = str(exc).lower()
    if "not verified" in text or "messagerejected" in text or "email address is not verified" in text:
        return (
            "SES sandbox/identity: verify the From address AND every recipient "
            "(or request production access) in AWS SES → Configuration → Identities."
        )
    if "accessdenied" in text or "not authorized" in text:
        return "IAM: ensure the AWS key can call ses:SendEmail in this region."
    if "invalidclienttokenid" in text or "signature" in text:
        return "Credentials: AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY look invalid."
    return ""


def send_transactional_email(
    to_email: str,
    subject: str,
    html_content: str,
    *,
    raise_on_error: bool = False,
    reply_to: str | None = None,
) -> dict | None:
    """Send one HTML email through AWS SES.

    Safe for FastAPI ``BackgroundTasks``: all failures are caught and logged with
    a full stack trace (``logger.exception``) unless ``raise_on_error`` is True.

    Args:
        to_email: Recipient address.
        subject: Message subject line.
        html_content: Full HTML body.
        raise_on_error: When True, propagate SES failures as RuntimeError
            instead of returning None (for callers that must surface
            delivery errors).
        reply_to: Optional Reply-To address (e.g. candidate email on support tickets).

    Returns:
        Dict with ``id`` (SES MessageId) on success, otherwise None when
        ``raise_on_error`` is False.
    """
    clean_email = clean_recipient_email(to_email)
    if not clean_email:
        logger.error(
            "SES send aborted: no valid recipient extracted from %r subject=%r",
            to_email,
            subject,
        )
        if raise_on_error:
            raise RuntimeError(f"Invalid recipient email: {to_email!r}")
        return None

    from_addr = _source_address(getattr(settings, "EMAIL_FROM", None))
    reply_addr = clean_recipient_email(reply_to) if reply_to else ""

    # EMAIL_FROM falls back to DEFAULT_EMAIL_FROM, so configuration hinges on
    # region + credentials rather than a (possibly blank) sender override.
    if not ses_configured():
        msg = (
            f"SES not configured; skipping email to {clean_email} subject={subject!r}. "
            "Set AWS_REGION, AWS_ACCESS_KEY_ID, and AWS_SECRET_ACCESS_KEY."
        )
        logger.warning(msg)
        if raise_on_error:
            raise RuntimeError(
                "SES is not configured (AWS_REGION / AWS credentials missing)"
            )
        return None

    logger.info(
        "SES send starting to=%s from=%s subject=%r region=%s reply_to=%s",
        clean_email,
        from_addr,
        subject,
        settings.AWS_REGION,
        reply_addr or None,
    )

    try:
        kwargs: dict[str, Any] = {
            "Source": from_addr,
            "Destination": {"ToAddresses": [clean_email]},
            "Message": {
                "Subject": {"Data": subject, "Charset": "UTF-8"},
                "Body": {"Html": {"Data": html_content, "Charset": "UTF-8"}},
            },
        }
        if reply_addr:
            kwargs["ReplyToAddresses"] = [reply_addr]
        response = _ses_client().send_email(**kwargs)
        message_id = response.get("MessageId")
        payload: dict[str, Any] = {"id": message_id, "MessageId": message_id}
        logger.info(
            "SES email sent successfully to=%s MessageId=%s subject=%r",
            clean_email,
            message_id,
            subject,
        )
        return payload
    except Exception as exc:  # noqa: BLE001 — BackgroundTasks must never raise silently
        hint = _ses_error_hint(exc)
        # logger.exception always includes a full traceback for journalctl / CloudWatch.
        logger.exception(
            "SES send FAILED to=%s from=%s subject=%r error=%s%s",
            clean_email,
            from_addr,
            subject,
            exc,
            f" | hint={hint}" if hint else "",
        )
        try:
            from botocore.exceptions import ClientError

            if isinstance(exc, ClientError):
                err = (exc.response or {}).get("Error") or {}
                logger.error(
                    "AWS SES ClientError code=%s message=%s to=%s",
                    err.get("Code"),
                    err.get("Message"),
                    clean_email,
                )
        except ImportError:
            pass
        if raise_on_error:
            detail = f"SES rejected the email: {exc}"
            if hint:
                detail = f"{detail} ({hint})"
            raise RuntimeError(detail) from exc
        return None


async def send_transactional_email_async(
    to_email: str,
    subject: str,
    html_content: str,
    *,
    raise_on_error: bool = False,
    reply_to: str | None = None,
) -> dict | None:
    """Async wrapper around the sync SES call (threadpool)."""
    send = functools.partial(
        send_transactional_email,
        to_email,
        subject,
        html_content,
        raise_on_error=raise_on_error,
        reply_to=reply_to,
    )
    return await run_in_threadpool(send)


def render_candidate_invite_html(
    *,
    candidate_name: str,
    package_title: str,
    access_code: str,
    corporate_name: str | None = None,
    origin: str | None = None,
    close_time: datetime | None = None,
    candidate_first_name: str | None = None,
) -> str:
    """HTML for the candidate assessment invite / magic-link email.

    Args:
        candidate_name: Candidate display name (legacy; unused in body copy).
        package_title: Assessment package title mapped to ``{package_name}``.
        access_code: Portal access code (``HM-XXXXXX-C`` PIN, not a UUID).
        corporate_name: Hiring company shown in the body.
        origin: Optional frontend origin for the assessment link.
        close_time: Package assessment window end (UTC), if enforced.
        candidate_first_name: Greeting name; defaults to ``Candidate``.

    Returns:
        Full HTML email document string.
    """
    del candidate_name  # Body uses first_name only; keep arg for call-site compat.
    first_name = html.escape((candidate_first_name or "").strip() or "Candidate")
    package_pill = _suite_name_pill(package_title)
    company = html.escape((corporate_name or "").strip() or "Your hiring organization")
    code = html.escape(access_code)
    link = html.escape(_assessment_invite_link(access_code, origin=origin))
    deadline_timestamp = html.escape(format_deadline_timestamp(close_time))
    deadline_line = (
        f'<p style="{_BODY_STYLE}margin:0 0 20px;">'
        f"<strong style=\"color:#1F2937;\">Deadline:</strong> "
        f'<span style="{_NUMERIC_FONT}{_TABULAR}font-weight:500;color:#1F2937;">{deadline_timestamp}</span>'
        f"</p>"
    )
    body = f"""
      <h1 style="{_HEADING_STYLE}">You're invited to complete few assessments</h1>
      <p style="{_BODY_STYLE}margin:0 0 20px;">
        Dear {first_name},
      </p>
      <p style="{_BODY_STYLE}margin:0 0 20px;">
        Your hiring organization <strong style="color:#1F2937;">{company}</strong>
        has requested you to complete few assessments for the role of
        {package_pill}.
      </p>
      {deadline_line}
      <p style="{_BODY_STYLE}margin:0 0 8px;">Your access code:</p>
      <div style="{_CODE_BOX_STYLE}">
        {code}
      </div>
      <a href="{link}" style="{_BUTTON_STYLE}">
        Start assessment
      </a>
      <div style="margin-top:28px;padding-top:16px;border-top:1px solid #E5E7EB;">
        <p style="font-size:13px;line-height:1.5;color:#4B5563;margin:0 0 8px;"><strong style="color:#1F2937;">Guidelines</strong></p>
        <ul style="margin:0;padding-left:18px;color:#4B5563;font-size:13px;line-height:1.55;">
          <li>Find a quiet place with a stable internet connection.</li>
          <li>Your answers autosave - you can leave and return with the same code.</li>
          <li>Complete each section in one sitting when possible.</li>
        </ul>
      </div>
      <p style="{_MUTED_STYLE}margin-top:28px;">If the button doesn't work, paste this link into your browser:<br>{link}</p>"""
    return _light_email_shell(body, origin=origin)


def render_hr_completion_html(
    *,
    hr_name: str | None,
    candidate_name: str,
    package_title: str,
    candidate_email: str,
    candidate_id: object | None = None,
    origin: str | None = None,
) -> str:
    """HTML alerting HR that a candidate finished and the report is ready.

    Args:
        hr_name: Optional greeting name (usually the company name).
        candidate_name: Completed candidate's name.
        package_title: Package title, rendered as the suite-name pill.
        candidate_email: Completed candidate's email.
        candidate_id: Candidate UUID. When set, the CTA deep-links to the
            candidate's report in the HR portal; otherwise to the HR dashboard.
        origin: Optional absolute frontend origin for links.

    Returns:
        Full HTML email document string.
    """
    greeting = html.escape((hr_name or "there").strip() or "there")
    cand = html.escape(candidate_name)
    title = _suite_name_pill(format_package_label(package_title))
    email = html.escape(candidate_email)
    dashboard_link = html.escape(hr_dashboard_link(origin=origin))
    if candidate_id is not None:
        cta_link = html.escape(hr_candidate_report_link(candidate_id, origin=origin))
        cta_label = "View report"
    else:
        cta_link = dashboard_link
        cta_label = "Open HR dashboard"
    body = f"""
      <h1 style="{_HEADING_STYLE}">Candidate completed assessment</h1>
      <p style="{_BODY_STYLE}margin:0 0 20px;">
        Hello <strong style="color:#1F2937;">{greeting}</strong>,
        <strong style="color:#1F2937;">{cand}</strong> ({email}) has finished the
        {title}.
        Their report is ready to review and download from the HR portal.
      </p>
      <a href="{cta_link}" style="{_BUTTON_STYLE}">
        {cta_label}
      </a>
      <p style="font-size:13px;line-height:1.55;color:#4B5563;margin:16px 0 0;">
        Or open the <a href="{dashboard_link}" style="color:#7048E2;font-weight:600;">HR dashboard</a>
        to track every candidate.
      </p>
      <p style="{_MUTED_STYLE}margin-top:28px;">If the button doesn't work, paste this link into your browser:<br>{cta_link}</p>
      <p style="{_MUTED_STYLE}margin-top:12px;">This is an automated notification from MindQ.</p>"""
    return _light_email_shell(body, origin=origin)


def render_candidate_nudge_html(
    *,
    candidate_name: str,
    package_title: str,
    access_code: str,
    origin: str | None = None,
) -> str:
    """HTML reminder for an incomplete candidate."""
    name = html.escape(candidate_name or "there")
    title = _suite_name_pill(format_package_label(package_title))
    code = html.escape(access_code)
    link = html.escape(_portal_link(access_code, origin=origin))
    body = f"""
      <h1 style="{_HEADING_STYLE}">Friendly reminder</h1>
      <p style="{_BODY_STYLE}margin:0 0 16px;">
        Hello <strong style="color:#1F2937;">{name}</strong>, please finish your
        {title} when you can.
      </p>
      <div style="{_CODE_BOX_STYLE}">
        {code}
      </div>
      <a href="{link}" style="{_BUTTON_STYLE}">
        Continue assessment
      </a>"""
    return _light_email_shell(body, origin=origin)


def render_package_share_html(
    *,
    corporate_name: str | None,
    package_title: str,
    access_code: str,
    origin: str | None = None,
) -> str:
    """HTML handing a client both candidate access and HR portal access for a package.

    Args:
        corporate_name: Client company display name.
        package_title: Published package title.
        access_code: Package access code, shown to candidates as the PIN.
        origin: Optional absolute frontend origin for links.

    Returns:
        Full HTML document for SES.
    """
    company = html.escape((corporate_name or "").strip() or "your team")
    label_text = format_package_label(package_title)
    title = html.escape(label_text)
    title_pill = _suite_name_pill(label_text)
    code = html.escape(access_code)
    candidate_link = html.escape(candidate_portal_link(access_code, origin=origin))
    hr_link = html.escape(hr_portal_login_link(origin=origin))
    section = "margin:0 0 20px;padding:16px;background:#F9FAFB;border:1px solid #E5E7EB;border-radius:8px;"
    label = "font-size:11px;font-weight:700;letter-spacing:0.08em;color:#7048E2;margin:0 0 10px;"
    section_body = "font-size:13px;line-height:1.55;color:#4B5563;margin:0 0 12px;"
    mono = "font-family:ui-monospace,Consolas,monospace;"
    button = (
        "display:inline-block;padding:10px 16px;background:#7048E2;color:#FFFFFF;"
        "text-decoration:none;border-radius:8px;font-weight:700;font-size:13px;"
    )
    body_html = f"""
      <h1 style="{_HEADING_STYLE}">Your <strong style="{_SUITE_HEADING_STYLE}">{title}</strong> is ready to share</h1>
      <p style="{_BODY_STYLE}margin:0 0 24px;">
        Hello <strong style="color:#1F2937;">{company}</strong>, your {title_pill} is live. Forward the candidate details below to applicants, and use the HR portal to track results.
      </p>

      <div style="{section}">
        <p style="{label}">CANDIDATE ACCESS</p>
        <p style="{section_body}">Candidates open this link and enter the PIN with their name and email.</p>
        <p style="font-size:12px;color:#4B5563;margin:0 0 4px;">Test link</p>
        <p style="{mono}font-size:13px;color:#1F2937;margin:0 0 12px;word-break:break-all;">
          <a href="{candidate_link}" style="color:#7048E2;">{candidate_link}</a>
        </p>
        <p style="font-size:12px;color:#4B5563;margin:0 0 4px;">PIN</p>
        <p style="{_NUMERIC_FONT}{_TABULAR}font-size:20px;font-weight:600;color:#1F2937;letter-spacing:0.08em;margin:0;">{code}</p>
      </div>

      <div style="{section}">
        <p style="{label}">HR PORTAL ACCESS</p>
        <p style="{section_body}">Sign in to follow candidate progress and download reports.</p>
        <a href="{hr_link}" style="{button}">Open HR portal</a>
        <p style="{mono}font-size:12px;color:#6B7280;margin:12px 0 0;word-break:break-all;">{hr_link}</p>
      </div>

      <p style="{_MUTED_STYLE}margin-top:28px;">This message was sent by MindQ on behalf of your account team.</p>"""
    return _light_email_shell(body_html, origin=origin)


def admin_otp_message(otp: str) -> str:
    """Plain-text body of the admin sign-in code email.

    Args:
        otp: Six-digit verification code.

    Returns:
        The sentence delivered to the admin inbox.
    """
    return f"Your MindQ Admin Verification Code is: {otp}. Valid for 5 minutes."


def render_universal_otp_html(portal_name: str, otp: str) -> str:
    """Microsoft-style verification-code email shared by every portal.

    Args:
        portal_name: Display name of the portal the code unlocks
            (e.g. ``"Admin Portal"``, ``"Candidate Portal"``).
        otp: Six-digit verification code.

    Returns:
        Light-theme HTML document with the code prominent in a gray box.
    """
    portal = html.escape(portal_name)
    code = html.escape(otp)
    body = f"""
      <p style="{_BODY_STYLE}margin:0 0 20px;">
        To access the <strong style="color:#1F2937;">{portal}</strong>, please use the verification code below. The code will expire in 5 minutes.
      </p>
      <div style="margin:0 0 24px;padding:20px 16px;background:#F3F4F6;border:1px solid #E5E7EB;border-radius:12px;text-align:center;">
        <span style="{_NUMERIC_FONT}{_TABULAR}font-size:30px;font-weight:600;letter-spacing:0.18em;padding-left:0.18em;line-height:1.2;color:#1F2937;">{code}</span>
      </div>
      <p style="font-size:13px;line-height:1.5;color:#4B5563;margin:0 0 24px;">If you did not request this code, you can ignore this email.</p>
      <p style="{_MUTED_STYLE}margin:0;padding-top:16px;border-top:1px solid #E5E7EB;">
        Need help? Contact us at <a href="mailto:support@mindqtalent.com" style="color:#0078D4;">support@mindqtalent.com</a>
      </p>"""
    return _light_email_shell(body)


def render_admin_otp_html(otp: str) -> str:
    """HTML wrapper for the admin sign-in code (universal OTP template).

    Args:
        otp: Six-digit verification code.

    Returns:
        HTML document from ``render_universal_otp_html`` for the Admin Portal.
    """
    return render_universal_otp_html("Admin Portal", otp)


async def _send_portal_otp_email(
    to_email: str, otp: str, *, portal_name: str, subject: str
) -> None:
    """Deliver a portal OTP through SES.

    Delivery failures always raise so the caller discards the challenge
    instead of issuing a temp token nobody can complete. The code itself is
    never written to logs, in any environment (P1-14).

    Args:
        to_email: Inbox that requested sign-in.
        otp: Six-digit verification code.
        portal_name: Portal display name used in the template and fallback.
        subject: Message subject line.

    Raises:
        RuntimeError: When the mailer is not configured or rejected the
            message.
    """
    try:
        result = await send_transactional_email_async(
            to_email,
            subject,
            render_universal_otp_html(portal_name, otp),
            raise_on_error=True,
        )
        if not result:
            raise RuntimeError("Verification email was not sent")
    except Exception as exc:  # noqa: BLE001 - normalized and re-raised below
        logger.error(
            "%s OTP SES delivery failed error=%s",
            portal_name,
            type(exc).__name__,
            extra={"event": "otp_delivery_failed", "portal": portal_name},
        )
        if isinstance(exc, RuntimeError):
            raise
        raise RuntimeError(f"Verification email was not sent: {exc}") from exc


async def send_admin_otp_email(to_email: str, otp: str) -> None:
    """Deliver an admin sign-in code (see ``_send_portal_otp_email``).

    Args:
        to_email: Admin inbox that just passed the password check.
        otp: Six-digit verification code.

    Raises:
        RuntimeError: In production, when delivery fails.
    """
    await _send_portal_otp_email(
        to_email,
        otp,
        portal_name="Admin Portal",
        subject="Your MindQ Admin Verification Code",
    )


def render_admin_password_reset_html(reset_url: str) -> str:
    """Build the HTML body for an admin password-reset email.

    Args:
        reset_url: One-time recovery ``action_link`` from Auth Admin.

    Returns:
        Full HTML document ready for SES.
    """
    safe_url = html.escape(reset_url, quote=True)
    body = f"""
      <h1 style="margin:0 0 12px;font-size:20px;font-weight:700;color:#1F2937;">
        Reset your MindQ admin password
      </h1>
      <p style="margin:0 0 20px;font-size:14px;line-height:1.55;color:#4B5563;">
        We received a request to reset the password for your Admin Portal account.
        This link expires after a short time and can be used once.
      </p>
      <p style="margin:0 0 24px;">
        <a href="{safe_url}"
           style="display:inline-block;padding:12px 18px;background:#4F46E5;color:#FFFFFF;
                  text-decoration:none;border-radius:8px;font-size:14px;font-weight:600;">
          Choose a new password
        </a>
      </p>
      <p style="margin:0;font-size:12px;line-height:1.5;color:#6B7280;">
        If you did not request this, you can ignore this email. Your password will stay the same.
      </p>
    """
    return _light_email_shell(body)


async def send_admin_password_reset_email(to_email: str, reset_url: str) -> None:
    """Email an admin a one-time password-recovery link via SES.

    Args:
        to_email: Ops admin inbox.
        reset_url: Absolute recovery action link.

    Raises:
        RuntimeError: When SES delivery fails (no silent fallback for resets).
    """
    result = await send_transactional_email_async(
        to_email,
        "Reset your MindQ admin password",
        render_admin_password_reset_html(reset_url),
        raise_on_error=True,
    )
    if not result:
        raise RuntimeError("Password reset email was not sent")


async def send_hr_otp_email(to_email: str, otp: str) -> None:
    """Deliver an HR/client sign-in code (see ``_send_portal_otp_email``).

    Args:
        to_email: HR inbox that requested sign-in. Cleaned again by
            ``send_transactional_email`` before SES dispatch.
        otp: Six-digit verification code.

    Raises:
        RuntimeError: In production, when delivery fails.
    """
    await _send_portal_otp_email(
        to_email,
        otp,
        portal_name="HR & Client Portal",
        subject="Your MindQ HR & Client Portal Verification Code",
    )


async def send_candidate_otp_email(to_email: str, otp: str) -> None:
    """Deliver a candidate sign-in code (see ``_send_portal_otp_email``).

    Args:
        to_email: Candidate inbox that requested a code.
        otp: Six-digit verification code.

    Raises:
        RuntimeError: In production, when delivery fails.
    """
    await _send_portal_otp_email(
        to_email,
        otp,
        portal_name="Candidate Portal",
        subject="Your MindQ Candidate Verification Code",
    )
