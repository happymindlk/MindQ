"""Admin forgot-password and change-password endpoints."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.admin_auth import router
from app.auth import HRUserContext, get_current_ops_user
from app.database import get_db
from app.services.admin_password import RESET_CONFIRMATION, AdminPasswordError


@pytest.fixture
def app():
    application = FastAPI()
    application.include_router(router, prefix="/admin/auth")

    async def _db():
        yield MagicMock()

    application.dependency_overrides[get_db] = _db
    return application


def test_forgot_password_always_returns_generic_confirmation(app):
    client = TestClient(app)
    with patch(
        "app.api.v1.admin_auth.request_admin_password_reset",
        new=AsyncMock(return_value=RESET_CONFIRMATION),
    ) as reset:
        res = client.post("/admin/auth/forgot-password", json={"email": "ops@mindq.com"})

    assert res.status_code == 200
    assert res.json()["detail"] == RESET_CONFIRMATION
    reset.assert_awaited_once()


def test_change_password_rejects_incorrect_current(app):
    ops_id = uuid4()
    corp_id = uuid4()

    async def _ops():
        return HRUserContext(
            user_id=ops_id, corporate_id=corp_id, email="ops@mindq.com", role="admin"
        )

    app.dependency_overrides[get_current_ops_user] = _ops
    client = TestClient(app)

    with patch(
        "app.api.v1.admin_auth.change_admin_password",
        new=AsyncMock(side_effect=AdminPasswordError("Incorrect current password.")),
    ):
        res = client.post(
            "/admin/auth/change-password",
            json={"current_password": "wrong-pass", "new_password": "new-secret1"},
            headers={"Authorization": "Bearer test-token"},
        )

    assert res.status_code == 400
    assert res.json()["detail"] == "Incorrect current password."


def test_change_password_success(app):
    ops_id = uuid4()
    corp_id = uuid4()

    async def _ops():
        return HRUserContext(
            user_id=ops_id, corporate_id=corp_id, email="ops@mindq.com", role="admin"
        )

    app.dependency_overrides[get_current_ops_user] = _ops
    client = TestClient(app)

    with patch(
        "app.api.v1.admin_auth.change_admin_password",
        new=AsyncMock(return_value=None),
    ) as change:
        res = client.post(
            "/admin/auth/change-password",
            json={"current_password": "old-secret1", "new_password": "new-secret1"},
            headers={"Authorization": "Bearer test-token"},
        )

    assert res.status_code == 200
    assert res.json()["detail"] == "Password updated."
    change.assert_awaited_once()
    kwargs = change.await_args.kwargs
    assert kwargs["current_password"] == "old-secret1"
    assert kwargs["new_password"] == "new-secret1"
    assert kwargs["access_token"] == "test-token"


def test_change_password_requires_bearer(app):
    ops_id = uuid4()
    corp_id = uuid4()

    async def _ops():
        return HRUserContext(
            user_id=ops_id, corporate_id=corp_id, email="ops@mindq.com", role="admin"
        )

    app.dependency_overrides[get_current_ops_user] = _ops
    client = TestClient(app)
    res = client.post(
        "/admin/auth/change-password",
        json={"current_password": "old-secret1", "new_password": "new-secret1"},
    )
    assert res.status_code == 401


def test_forgot_password_forwards_redirect_to(app):
    client = TestClient(app)
    with patch(
        "app.api.v1.admin_auth.request_admin_password_reset",
        new=AsyncMock(return_value=RESET_CONFIRMATION),
    ) as reset:
        res = client.post(
            "/admin/auth/forgot-password",
            json={
                "email": "ops@mindq.com",
                "redirect_to": "https://mindq.pages.dev/admin/reset-password",
            },
        )

    assert res.status_code == 200
    assert reset.await_args.args[2] == "https://mindq.pages.dev/admin/reset-password"


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        (None, "https://app.example.test/admin/reset-password"),
        ("", "https://app.example.test/admin/reset-password"),
        (
            "https://mindq.pages.dev/admin/reset-password",
            "https://mindq.pages.dev/admin/reset-password",
        ),
        (
            "https://mindq.pages.dev/admin/reset-password/",
            "https://mindq.pages.dev/admin/reset-password",
        ),
        # Untrusted origin, wrong path, extras, or credentials → fallback.
        ("https://evil.example.com/admin/reset-password", "https://app.example.test/admin/reset-password"),
        ("https://evil.pages.dev/admin/reset-password", "https://app.example.test/admin/reset-password"),
        ("https://mindq.pages.dev/admin/dashboard", "https://app.example.test/admin/reset-password"),
        ("https://mindq.pages.dev/admin/reset-password?next=x", "https://app.example.test/admin/reset-password"),
        ("https://u:p@mindq.pages.dev/admin/reset-password", "https://app.example.test/admin/reset-password"),
        ("javascript:alert(1)", "https://app.example.test/admin/reset-password"),
    ],
)
def test_resolve_reset_redirect(requested, expected):
    from app.services import admin_password

    with patch.object(
        admin_password, "resolve_frontend_origin", return_value="https://app.example.test"
    ):
        assert admin_password.resolve_reset_redirect(requested) == expected


@pytest.mark.asyncio
async def test_request_reset_uses_validated_redirect():
    from app.services import admin_password

    with (
        patch.object(admin_password, "find_ops_role_for_email", new=AsyncMock(return_value="admin")),
        patch.object(admin_password, "resolve_frontend_origin", return_value="https://app.example.test"),
        patch.object(
            admin_password, "generate_password_recovery_link", return_value="https://link"
        ) as gen,
        patch.object(admin_password, "send_admin_password_reset_email", new=AsyncMock()),
    ):
        await admin_password.request_admin_password_reset(
            MagicMock(), "ops@mindq.com", "https://evil.example.com/admin/reset-password"
        )

    gen.assert_called_once_with("ops@mindq.com", "https://app.example.test/admin/reset-password")
