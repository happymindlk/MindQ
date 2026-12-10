import logging
from unittest.mock import MagicMock

import pytest

from datetime import datetime, timezone

from app.services.email import (
    _source_address,
    clean_recipient_email,
    format_deadline_timestamp,
    format_package_label,
    render_admin_password_reset_html,
    render_candidate_invite_html,
    render_candidate_nudge_html,
    render_hr_completion_html,
    render_package_share_html,
    render_universal_otp_html,
    resolve_frontend_origin,
    send_admin_otp_email,
    send_candidate_otp_email,
    send_transactional_email,
)
from app.services.email_service import EmailService


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", "Assessment"),
        ("   ", "Assessment"),
        ("Backend Pack", "Backend Pack Assessment"),
        ("Community Coordinator Package", "Community Coordinator Assessment"),
        (
            "Community Coordinator Package assessment package",
            "Community Coordinator Assessment",
        ),
        ("Leadership assessment package", "Leadership Assessment"),
        ("Leadership Assessment Package", "Leadership Assessment"),
        ("Operations Assessment", "Operations Assessment"),
        ("Operations Assessment Assessment", "Operations Assessment"),
    ],
)
def test_format_package_label(raw, expected):
    assert format_package_label(raw) == expected


@pytest.mark.asyncio
async def test_nudge_without_ses_returns_false(monkeypatch, caplog):
    monkeypatch.setattr("app.services.email.settings.EMAIL_FROM", "")
    monkeypatch.setattr("app.services.email.settings.AWS_REGION", "")

    with caplog.at_level(logging.WARNING, logger="app.email"):
        ok = await EmailService.send_nudge_email(
            email="jane@example.com",
            name="Jane",
            access_code="HM-ABCDEF-1",
            package_title="Engineering Aptitude",
        )

    assert ok is False
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "SES not configured" in logged
    assert "jane@example.com" in logged


def test_send_transactional_email_success(monkeypatch):
    monkeypatch.setattr("app.services.email.settings.EMAIL_FROM", "MindQ <noreply@example.com>")
    monkeypatch.setattr("app.services.email.settings.AWS_REGION", "us-east-1")
    monkeypatch.setattr("app.services.email.settings.AWS_ACCESS_KEY_ID", "AKIATEST")
    monkeypatch.setattr("app.services.email.settings.AWS_SECRET_ACCESS_KEY", "secret")

    fake_client = MagicMock()
    fake_client.send_email.return_value = {"MessageId": "msg_123"}
    monkeypatch.setattr("app.services.email._ses_client", lambda: fake_client)

    result = send_transactional_email(
        "jane@example.com",
        "Hello",
        "<p>Hi</p>",
    )
    assert result == {"id": "msg_123", "MessageId": "msg_123"}
    fake_client.send_email.assert_called_once()
    call_kwargs = fake_client.send_email.call_args.kwargs
    assert call_kwargs["Destination"]["ToAddresses"] == ["jane@example.com"]
    assert call_kwargs["Source"] == "MindQ <noreply@example.com>"


def test_send_transactional_email_logs_client_error(monkeypatch, caplog):
    monkeypatch.setattr("app.services.email.settings.EMAIL_FROM", "MindQ <noreply@example.com>")
    monkeypatch.setattr("app.services.email.settings.AWS_REGION", "us-east-1")
    monkeypatch.setattr("app.services.email.settings.AWS_ACCESS_KEY_ID", "AKIATEST")
    monkeypatch.setattr("app.services.email.settings.AWS_SECRET_ACCESS_KEY", "secret")

    from botocore.exceptions import ClientError

    err = ClientError(
        {
            "Error": {
                "Code": "MessageRejected",
                "Message": "Email address is not verified.",
            }
        },
        "SendEmail",
    )
    fake_client = MagicMock()
    fake_client.send_email.side_effect = err
    monkeypatch.setattr("app.services.email._ses_client", lambda: fake_client)

    with caplog.at_level(logging.ERROR, logger="app.email"):
        result = send_transactional_email("muhamadnas44@gmail.com", "Hello", "<p>Hi</p>")

    assert result is None
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "SES send FAILED" in logged
    assert "not verified" in logged.lower() or "MessageRejected" in logged
    assert "sandbox" in logged.lower() or "Identities" in logged


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  pat@example.com  ", "pat@example.com"),
        ("Pat Lee <pat@example.com>", "pat@example.com"),
        ('"Pat Lee" <pat@example.com>;', "pat@example.com"),
        ("<pat@example.com>", "pat@example.com"),
        ("not-an-email", ""),
        (None, ""),
    ],
)
def test_clean_recipient_email(raw, expected):
    assert clean_recipient_email(raw) == expected


def test_source_address_falls_back_to_mindq_sender():
    assert _source_address(None) == "MindQ <noreply@mindqtalent.com>"
    assert _source_address("") == "MindQ <noreply@mindqtalent.com>"
    assert _source_address("MindQ <noreply@mindqtalent.com>") == (
        "MindQ <noreply@mindqtalent.com>"
    )


def test_send_transactional_email_sanitizes_recipient_and_sender(monkeypatch):
    monkeypatch.setattr("app.services.email.settings.EMAIL_FROM", "")
    monkeypatch.setattr("app.services.email.settings.AWS_REGION", "us-east-1")
    monkeypatch.setattr("app.services.email.settings.AWS_ACCESS_KEY_ID", "AKIATEST")
    monkeypatch.setattr("app.services.email.settings.AWS_SECRET_ACCESS_KEY", "secret")

    fake_client = MagicMock()
    fake_client.send_email.return_value = {"MessageId": "msg_clean"}
    monkeypatch.setattr("app.services.email._ses_client", lambda: fake_client)

    result = send_transactional_email(
        "  Pat Lee <pat@example.com> ",
        "Hello",
        "<p>Hi</p>",
    )

    assert result == {"id": "msg_clean", "MessageId": "msg_clean"}
    call_kwargs = fake_client.send_email.call_args.kwargs
    assert call_kwargs["Destination"]["ToAddresses"] == ["pat@example.com"]
    assert call_kwargs["Source"] == "MindQ <noreply@mindqtalent.com>"


def test_resolve_frontend_origin_prefers_settings(monkeypatch):
    monkeypatch.setattr(
        "app.services.email.settings.FRONTEND_URL", "https://app.example.test"
    )
    assert resolve_frontend_origin() == "https://app.example.test"


def test_resolve_frontend_origin_falls_back_to_production(monkeypatch):
    monkeypatch.setattr("app.services.email.settings.FRONTEND_URL", "")
    monkeypatch.setattr("app.services.email.settings.PORTAL_URL", "")
    assert resolve_frontend_origin() == "https://mindq.pages.dev"


@pytest.mark.asyncio
async def test_invite_email_includes_guidelines(monkeypatch):
    captured = {}

    async def fake_send(to_email, subject, html_content, raise_on_error=False):
        captured["to"] = to_email
        captured["subject"] = subject
        captured["html"] = html_content
        return {"id": "msg_invite"}

    monkeypatch.setattr(
        "app.services.email_service.send_transactional_email_async",
        fake_send,
    )
    ok = await EmailService.send_candidate_invite_email(
        email="pat@example.com",
        name="Pat",
        access_code="HM-ABCDEF-G",
        package_title="Backend Pack",
        corporate_name="Acme Corp",
        origin="https://mindq.pages.dev",
        candidate_first_name="Pat",
    )
    assert ok is True
    assert captured["subject"] == "MindQ invited you: Backend Pack Assessments"
    assert "You're invited to complete few assessments" in captured["html"]
    assert "Dear Pat," in captured["html"]
    assert "Your hiring organization" in captured["html"]
    assert "Acme Corp" in captured["html"]
    assert "for the role of" in captured["html"]
    assert "Backend Pack" in captured["html"]
    assert "HM-ABCDEF-G" in captured["html"]
    assert "Guidelines" in captured["html"]
    assert "Start assessment" in captured["html"]
    assert "https://mindq.pages.dev/portal?code=HM-ABCDEF-G" in captured["html"]
    assert "No fixed deadline" in captured["html"]
    assert "MindQ (Pvt) Ltd" in captured["html"]
    assert "Level 35, West Tower, World Trade Center," in captured["html"]
    assert "Colombo 01, Sri Lanka." in captured["html"]
    assert "support@mindqtalent.com" in captured["html"]
    assert "color:#60A5FA" in captured["html"]
    assert 'max-width:120px' in captured["html"]
    assert "Unsubscribe" not in captured["html"]
    assert "Brevo" not in captured["html"]
    assert "newsletter" not in captured["html"].lower()


def test_format_deadline_timestamp_and_invite_html():
    assert format_deadline_timestamp(None) == "No fixed deadline"
    # Late-evening SLT deadline stored as UTC must keep the Sri Lanka calendar day.
    deadline = datetime(2026, 11, 12, 18, 29, tzinfo=timezone.utc)
    stamp = format_deadline_timestamp(deadline)
    assert stamp == "November 12, 2026 at 11:59 PM (Sri Lanka Time - GMT+5:30)"
    html = render_candidate_invite_html(
        candidate_name="Pat",
        package_title="Backend Pack",
        access_code="HM-1",
        corporate_name="Acme",
        close_time=deadline,
    )
    assert "Deadline:" in html
    assert stamp in html
    assert "No fixed deadline" not in html
    assert "UTC" not in stamp


@pytest.mark.asyncio
async def test_email_service_senders_sanitize_recipients(monkeypatch):
    captured = {}

    async def fake_send(to_email, subject, html_content, raise_on_error=False):
        captured["to"] = to_email
        return {"id": "msg_clean"}

    monkeypatch.setattr(
        "app.services.email_service.send_transactional_email_async", fake_send
    )

    assert await EmailService.send_candidate_invite_email(
        email=" Pat Lee <pat@example.com> ",
        name="Pat",
        access_code="AP-TEST-1",
        package_title="Backend Pack",
    )
    assert captured["to"] == "pat@example.com"

    assert await EmailService.send_nudge_email(
        email=" Jane <jane@example.com>; ",
        name="Jane",
        access_code="AP-TEST-1",
        package_title="Backend Pack",
    )
    assert captured["to"] == "jane@example.com"

    assert await EmailService.send_hr_completion_email(
        hr_email=" HR <hr@example.com> ",
        hr_name="Harriet",
        candidate_name="Pat",
        package_title="Backend Pack",
        candidate_email="pat@example.com",
    )
    assert captured["to"] == "hr@example.com"


@pytest.mark.asyncio
@pytest.mark.parametrize("environment,debug", [("qa", True), ("staging", False), ("development", True)])
async def test_admin_otp_never_logged_and_raises_in_any_env(monkeypatch, caplog, environment, debug):
    """P1-14: an SES failure raises everywhere and the code never reaches logs."""
    monkeypatch.setattr("app.services.email.settings.ENVIRONMENT", environment)
    monkeypatch.setattr("app.services.email.settings.DEBUG", debug)

    async def _rejected(*_args, **_kwargs):
        raise RuntimeError("SES rejected the email: MessageRejected: not verified")

    monkeypatch.setattr(
        "app.services.email.send_transactional_email_async", _rejected
    )

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(RuntimeError, match="MessageRejected"):
            await send_admin_otp_email("ops@mindq.test", "482916")

    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "482916" not in logged
    assert "OTP FALLBACK" not in logged


@pytest.mark.asyncio
async def test_admin_otp_raises_in_production(monkeypatch):
    monkeypatch.setattr("app.services.email.settings.ENVIRONMENT", "production")
    monkeypatch.setattr("app.services.email.settings.DEBUG", False)

    async def _rejected(*_args, **_kwargs):
        raise RuntimeError("SES rejected the email: MessageRejected: not verified")

    monkeypatch.setattr(
        "app.services.email.send_transactional_email_async", _rejected
    )

    with pytest.raises(RuntimeError, match="MessageRejected"):
        await send_admin_otp_email("ops@mindq.test", "482916")


@pytest.mark.asyncio
async def test_candidate_invite_logs_dispatch_even_when_ses_fails(monkeypatch, caplog):
    async def fake_send(to_email, subject, html_content, raise_on_error=False):
        return None

    monkeypatch.setattr(
        "app.services.email_service.send_transactional_email_async",
        fake_send,
    )
    with caplog.at_level(logging.INFO, logger="app.email_service"):
        ok = await EmailService.send_candidate_invite_email(
            email="Pat <pat@example.com>",
            name="Pat",
            access_code="AP-TEST-9",
            package_title="Backend Pack",
            origin="https://qa.app.mindqtalent.com",
        )

    assert ok is False
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "[INVITE DISPATCHED] Candidate=pat@example.com" in logged
    # P1-15: the access PIN is masked and the link loses its ?code= query.
    assert "AP-TEST-9" not in logged
    assert "Code=***-9" in logged
    assert "Link=https://qa.app.mindqtalent.com/portal " in logged + " "
    assert "[INVITE FAILED]" in logged


DARK_MARKERS = ("#0B0F17", "#111827", "ASSESS PULSE", "#6B4CE8")


COMPANY_FOOTER_MARKERS = (
    "MindQ (Pvt) Ltd",
    "Level 35, West Tower, World Trade Center,",
    "Colombo 01, Sri Lanka.",
)


def _all_templates() -> dict[str, str]:
    return {
        "invite": render_candidate_invite_html(
            candidate_name="Pat",
            package_title="Backend Pack",
            access_code="HM-1",
            corporate_name="Acme",
            origin="https://qa.example.test",
        ),
        "nudge": render_candidate_nudge_html(
            candidate_name="Pat",
            package_title="Backend Pack",
            access_code="HM-1",
            origin="https://qa.example.test",
        ),
        "hr_completion": render_hr_completion_html(
            hr_name="Acme",
            candidate_name="Pat Lee",
            package_title="Backend Pack",
            candidate_email="pat@example.com",
        ),
        "package_share": render_package_share_html(
            corporate_name="Acme",
            package_title="Backend Pack",
            access_code="HM-1",
            origin="https://qa.example.test",
        ),
        "admin_otp": render_universal_otp_html("Admin Portal", "123456"),
        "candidate_otp": render_universal_otp_html("Candidate Portal", "654321"),
        "admin_password_reset": render_admin_password_reset_html(
            "https://qa.example.test/reset?token=abc"
        ),
    }


def test_all_email_templates_use_the_light_theme():
    for name, html_content in _all_templates().items():
        assert "#FFFFFF" in html_content, name
        assert "#F9FAFB" in html_content, name
        assert "/branding/logo-light.png" in html_content, name
        assert 'alt="MindQ"' in html_content, name
        for marker in DARK_MARKERS:
            assert marker not in html_content, (name, marker)


def test_all_transactional_emails_include_company_footer():
    for name, html_content in _all_templates().items():
        for marker in COMPANY_FOOTER_MARKERS:
            assert marker in html_content, (name, marker)


def test_template_buttons_use_brand_indigo():
    templates = _all_templates()
    assert "#7048E2" in templates["invite"]
    assert "#7048E2" in templates["package_share"]


def test_universal_otp_is_prominent_escaped_and_time_boxed():
    html_content = render_universal_otp_html("Candidate Portal", "482916")
    assert "Candidate Portal" in html_content
    assert "482916" in html_content
    assert (
        "To access the <strong style=\"color:#1F2937;\">Candidate Portal</strong>, "
        "please use the verification code below. "
        "The code will expire in 5 minutes." in html_content
    )
    assert "font-size:30px" in html_content
    assert "font-weight:600" in html_content
    assert "letter-spacing:0.18em" in html_content
    assert "tabular-nums" in html_content
    assert "'Plus Jakarta Sans'" in html_content
    assert "monospace" not in html_content
    assert "mailto:support@mindqtalent.com" in html_content
    assert "support@mindqtalent.com" in html_content

    malicious = render_universal_otp_html("<script>alert(1)</script>", "<b>1</b>")
    assert "<script>" not in malicious
    assert "&lt;script&gt;" in malicious
    assert "<b>1</b>" not in malicious


@pytest.mark.asyncio
async def test_candidate_otp_sender_uses_universal_template(monkeypatch):
    captured = {}

    async def fake_send(to_email, subject, html_content, raise_on_error=False):
        captured.update(to=to_email, subject=subject, html=html_content)
        return {"id": "msg_otp"}

    monkeypatch.setattr("app.services.email.send_transactional_email_async", fake_send)
    await send_candidate_otp_email("ada@example.com", "482916")
    assert captured["to"] == "ada@example.com"
    assert captured["subject"] == "Your MindQ Candidate Verification Code"
    assert "Candidate Portal" in captured["html"]
    assert "482916" in captured["html"]


@pytest.mark.asyncio
async def test_candidate_otp_never_logged_on_ses_failure(monkeypatch, caplog):
    monkeypatch.setattr("app.services.email.settings.ENVIRONMENT", "qa")
    monkeypatch.setattr("app.services.email.settings.DEBUG", True)

    async def _rejected(*_args, **_kwargs):
        raise RuntimeError("SES rejected the email: MessageRejected: not verified")

    monkeypatch.setattr("app.services.email.send_transactional_email_async", _rejected)

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(RuntimeError, match="MessageRejected"):
            await send_candidate_otp_email("ada@example.com", "482916")

    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "482916" not in logged
    assert "Candidate Portal OTP SES delivery failed" in logged


@pytest.mark.asyncio
async def test_candidate_otp_raises_in_production(monkeypatch):
    monkeypatch.setattr("app.services.email.settings.ENVIRONMENT", "production")
    monkeypatch.setattr("app.services.email.settings.DEBUG", False)

    async def _rejected(*_args, **_kwargs):
        raise RuntimeError("SES rejected the email: MessageRejected: not verified")

    monkeypatch.setattr("app.services.email.send_transactional_email_async", _rejected)

    with pytest.raises(RuntimeError, match="MessageRejected"):
        await send_candidate_otp_email("ada@example.com", "482916")


@pytest.mark.asyncio
async def test_hr_completion_email(monkeypatch):
    captured = {}

    async def fake_send(to_email, subject, html_content, raise_on_error=False):
        captured["to"] = to_email
        captured["subject"] = subject
        captured["html"] = html_content
        return {"id": "msg_hr"}

    monkeypatch.setattr(
        "app.services.email_service.send_transactional_email_async",
        fake_send,
    )
    ok = await EmailService.send_hr_completion_email(
        "hr@acme.com",
        candidate_name="Pat Lee",
        candidate_email="pat@example.com",
        package_title="Backend Pack",
        hr_name="Acme Corp",
    )
    assert ok is True
    assert captured["to"] == "hr@acme.com"
    assert captured["subject"] == (
        "Report ready: Pat Lee completed Backend Pack Assessment"
    )
    assert "Backend Pack Assessment" in captured["html"]
    assert "Assessment Package" not in captured["html"]
    assert captured["html"].lower().count("assessment") >= 1
    assert "finished" in captured["html"].lower() or "completed" in captured["html"].lower()


@pytest.mark.asyncio
async def test_nudge_subject_uses_assessment_package_label(monkeypatch):
    captured = {}

    async def fake_send(to_email, subject, html_content, raise_on_error=False):
        captured["subject"] = subject
        captured["html"] = html_content
        return {"id": "msg_nudge"}

    monkeypatch.setattr(
        "app.services.email_service.send_transactional_email_async",
        fake_send,
    )
    ok = await EmailService.send_nudge_email(
        email="jane@example.com",
        name="Jane",
        access_code="HM-1",
        package_title="Community Coordinator Package",
    )
    assert ok is True
    assert captured["subject"] == (
        "Friendly Reminder: Complete your Community Coordinator Assessment"
    )
    assert "Community Coordinator Assessment" in captured["html"]
    assert "Assessment Assessment" not in captured["html"]
    assert "Assessment Package" not in captured["html"]


def test_templates_append_assessment_package_without_doubling():
    invite = render_candidate_invite_html(
        candidate_name="Pat",
        package_title="Backend Pack",
        access_code="HM-1",
        corporate_name="Acme",
        candidate_first_name="Pat",
    )
    assert "Backend Pack" in invite
    assert "You're invited to complete few assessments" in invite
    assert "Dear Pat," in invite
    assert "MindQ (Pvt) Ltd" in invite

    already = render_hr_completion_html(
        hr_name="Acme",
        candidate_name="Pat",
        package_title="Backend Pack assessment package",
        candidate_email="pat@example.com",
    )
    assert "Backend Pack Assessment" in already
    assert "Assessment Assessment" not in already
    assert "Assessment Package" not in already

    share = render_package_share_html(
        corporate_name="Acme",
        package_title="Analyst Package",
        access_code="HM-1",
    )
    assert "Analyst Assessment" in share
    assert "Package Assessment" not in share
    assert "Assessment Package" not in share


_PILL_MARKERS = (
    "font-weight:600;",
    "color:#5B21B6;",
    "background-color:#F5F3FF;",
    "border:1px solid #DDD6FE;",
    "padding:3px 10px;",
    "border-radius:6px;",
)


def _pill_for(html_content: str, label: str) -> str:
    """Return the pill <span> wrapping ``label`` (fails if absent)."""
    import re

    match = re.search(r'<span style="([^"]*)">' + re.escape(label) + "</span>", html_content)
    assert match, f"no pill around {label!r}"
    return match.group(1)


@pytest.mark.parametrize(
    ("key", "label"),
    [
        ("invite", "Backend Pack"),
        ("nudge", "Backend Pack Assessment"),
        ("hr_completion", "Backend Pack Assessment"),
        ("package_share", "Backend Pack Assessment"),
    ],
)
def test_suite_name_renders_as_highlighted_pill(key, label):
    style = _pill_for(_all_templates()[key], label)
    for marker in _PILL_MARKERS:
        assert marker in style
    assert "sans-serif" in style


def test_suite_name_pill_escapes_and_falls_back():
    hostile = render_candidate_invite_html(
        candidate_name="Pat",
        package_title="<b>x</b>",
        access_code="HM-1",
        corporate_name="Acme",
    )
    assert "<b>x</b>" not in hostile
    _pill_for(hostile, "&lt;b&gt;x&lt;/b&gt;")

    blank = render_candidate_invite_html(
        candidate_name="Pat",
        package_title="   ",
        access_code="HM-1",
        corporate_name="Acme",
    )
    _pill_for(blank, "Assessment")


def test_hr_invite_heading_suite_name_is_bold():
    share = render_package_share_html(
        corporate_name="Acme",
        package_title="<i>Backend</i> Pack",
        access_code="HM-1",
    )
    assert (
        '<h1 style="font-size:22px;margin:0 0 12px;color:#1F2937;">Your '
        '<strong style="font-weight:700;color:#5B21B6;">'
        "&lt;i&gt;Backend&lt;/i&gt; Pack Assessment</strong> is ready to share</h1>"
    ) in share


def test_hr_completion_links_to_candidate_report_and_dashboard():
    candidate_id = "3f2b6c1e-0000-4000-8000-000000000001"
    html_body = render_hr_completion_html(
        hr_name="Acme",
        candidate_name="Pat Lee",
        package_title="Backend Pack",
        candidate_email="pat@example.com",
        candidate_id=candidate_id,
        origin="https://qa.example.test/",
    )
    report = f"https://qa.example.test/client/candidates/{candidate_id}"
    assert f'<a href="{report}" style="display:inline-block;' in html_body
    assert "View report" in html_body
    assert 'href="https://qa.example.test/client/dashboard"' in html_body
    assert f"paste this link into your browser:<br>{report}" in html_body


def test_hr_completion_without_candidate_id_falls_back_to_dashboard():
    html_body = render_hr_completion_html(
        hr_name="Acme",
        candidate_name="Pat Lee",
        package_title="Backend Pack",
        candidate_email="pat@example.com",
        origin="https://qa.example.test",
    )
    assert "View report" not in html_body
    assert "Open HR dashboard" in html_body
    assert "/client/candidates/" not in html_body


@pytest.mark.asyncio
async def test_send_hr_completion_email_passes_report_deep_link(monkeypatch):
    captured: dict[str, str] = {}

    async def fake_send(to, subject, html_body, **_kwargs):
        captured["html"] = html_body
        return "msg-1"

    monkeypatch.setattr(
        "app.services.email_service.send_transactional_email_async", fake_send
    )
    assert await EmailService.send_hr_completion_email(
        "hr@acme.com",
        candidate_name="Pat",
        candidate_email="pat@example.com",
        package_title="Backend Pack",
        candidate_id="abc-123",
    )
    assert "/client/candidates/abc-123" in captured["html"]
