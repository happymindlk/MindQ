"""High-level transactional email helpers (invite, nudge, HR completion)."""
from __future__ import annotations

import logging
from datetime import datetime

from app.services.email import (
    _assessment_invite_link,
    clean_recipient_email,
    format_package_label,
    render_candidate_invite_html,
    render_candidate_nudge_html,
    render_hr_completion_html,
    send_transactional_email_async,
)

from app.services.email import redact_access_code, redact_link

logger = logging.getLogger("app.email_service")


class EmailService:
    @staticmethod
    async def send_nudge_email(
        email: str,
        name: str,
        access_code: str,
        package_title: str,
        *,
        origin: str | None = None,
    ) -> bool:
        """Send a transactional reminder to complete an assessment.

        Args:
            email: Candidate email.
            name: Candidate display name.
            access_code: Package access code.
            package_title: Assessment package title.
            origin: Optional frontend origin for portal links.

        Returns:
            True when SES accepted the message; False when unconfigured or failed.
        """
        label = format_package_label(package_title)
        subject = f"Friendly Reminder: Complete your {label}"
        html_body = render_candidate_nudge_html(
            candidate_name=name,
            package_title=package_title,
            access_code=access_code,
            origin=origin,
        )
        clean_email = clean_recipient_email(email)
        result = await send_transactional_email_async(
            clean_email or email, subject, html_body
        )
        return result is not None

    @staticmethod
    async def send_candidate_invite_email(
        email: str,
        name: str,
        access_code: str,
        package_title: str,
        corporate_name: str | None = None,
        *,
        raise_on_error: bool = False,
        origin: str | None = None,
        close_time: datetime | None = None,
        candidate_first_name: str | None = None,
    ) -> bool:
        """Send assessment invite with portal magic link and guidelines.

        Args:
            email: Candidate email.
            name: Candidate display name (legacy; kept for call-site compat).
            access_code: Unique candidate PIN (``HM-XXXXXX-C``), not a UUID.
            package_title: Assessment package title mapped to ``{package_name}``.
            corporate_name: Hiring company shown in the email body.
            raise_on_error: When True, propagate SES failures.
            origin: Optional frontend origin for assessment links.
            close_time: Package assessment window end (UTC), if enforced.
            candidate_first_name: Greeting name; defaults to ``Candidate``.

        Returns:
            True when SES accepted the message; False when unconfigured or failed.
        """
        clean_email = clean_recipient_email(email)
        link = _assessment_invite_link(access_code, origin=origin)
        # Logged before SES is attempted; the PIN and link query are masked
        # (P1-15). Testers read the code from the Client Portal instead.
        logger.info(
            "[INVITE DISPATCHED] Candidate=%s Code=%s Link=%s",
            clean_email or email,
            redact_access_code(access_code),
            redact_link(link),
        )
        package_name = (package_title or "").strip() or "Assessment"
        company = (corporate_name or "").strip() or "Your hiring organization"
        first_name = (candidate_first_name or "").strip() or "Candidate"
        subject = f"MindQ invited you: {package_name} Assessments"
        html_body = render_candidate_invite_html(
            candidate_name=name,
            package_title=package_name,
            access_code=access_code,
            corporate_name=company,
            origin=origin,
            close_time=close_time,
            candidate_first_name=first_name,
        )
        try:
            result = await send_transactional_email_async(
                clean_email or email,
                subject,
                html_body,
                raise_on_error=raise_on_error,
            )
        except Exception:  # noqa: BLE001 - logged, then re-raised if requested
            logger.exception(
                "[INVITE FAILED] Candidate=%s Code=%s Link=%s",
                clean_email or email,
                redact_access_code(access_code),
                redact_link(link),
            )
            if raise_on_error:
                raise
            return False
        if result:
            logger.info(
                "[INVITE SENT] Candidate=%s Code=%s MessageId=%s Link=%s",
                clean_email or email,
                redact_access_code(access_code),
                result.get("MessageId") or result.get("id"),
                redact_link(link),
            )
            return True
        logger.error(
            "[INVITE FAILED] Candidate=%s Code=%s Link=%s result=None "
            "(SES not configured or rejected; see SES logs above)",
            clean_email or email,
            redact_access_code(access_code),
            redact_link(link),
        )
        return False

    @staticmethod
    async def send_hr_completion_email(
        hr_email: str,
        *,
        candidate_name: str,
        candidate_email: str,
        package_title: str,
        hr_name: str | None = None,
        candidate_id: object | None = None,
    ) -> bool:
        """Notify HR that a candidate finished and the report is ready.

        Args:
            hr_email: Corporate contact email.
            candidate_name: Completed candidate name.
            candidate_email: Completed candidate email.
            package_title: Package title.
            hr_name: Optional greeting name.
            candidate_id: Candidate UUID for the "View report" deep link.

        Returns:
            True when SES accepted the message; False when unconfigured or failed.
        """
        label = format_package_label(package_title)
        subject = f"Report ready: {candidate_name} completed {label}"
        html_body = render_hr_completion_html(
            hr_name=hr_name,
            candidate_name=candidate_name,
            package_title=package_title,
            candidate_email=candidate_email,
            candidate_id=candidate_id,
        )
        clean_hr_email = clean_recipient_email(hr_email)
        result = await send_transactional_email_async(
            clean_hr_email or hr_email, subject, html_body
        )
        return result is not None
