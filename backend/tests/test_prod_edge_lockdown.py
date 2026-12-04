"""Production edge lockdown: exact-match CORS and Host checks (checklist §5)."""
from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from app import main as main_mod
from app.config import Settings

PROD_ORIGIN = "https://app.mindqtalent.com"


@pytest.fixture
def production(monkeypatch):
    monkeypatch.setattr(main_mod.settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(main_mod.settings, "CORS_ORIGINS", PROD_ORIGIN)
    monkeypatch.setattr(main_mod.settings, "FRONTEND_URL", PROD_ORIGIN)
    monkeypatch.setattr(main_mod, "allowed_origins", [PROD_ORIGIN])


# --- CORS --------------------------------------------------------------------


def test_production_allows_only_configured_origin(production):
    assert main_mod._build_allowed_origins() == [PROD_ORIGIN]
    assert main_mod.is_origin_allowed(PROD_ORIGIN)


@pytest.mark.parametrize(
    "origin",
    [
        "https://qa.app.mindqtalent.com",
        "https://mindq.pages.dev",
        "https://pr-42.mindq.pages.dev",
        "https://anything.mindqtalent.com",
        "http://localhost:5173",
    ],
)
def test_production_rejects_qa_preview_and_subdomains(production, origin):
    assert not main_mod.is_origin_allowed(origin)


def test_production_disables_origin_regex(production):
    assert main_mod._origin_regex() is None


def test_non_production_keeps_qa_defaults_and_regex(monkeypatch):
    monkeypatch.setattr(main_mod.settings, "ENVIRONMENT", "qa")
    origins = main_mod._build_allowed_origins()
    assert "https://qa.app.mindqtalent.com" in origins
    assert "https://mindq.pages.dev" in origins
    assert main_mod._origin_regex() == main_mod.ALLOW_ORIGIN_REGEX
    assert main_mod.is_origin_allowed("https://pr-42.mindq.pages.dev")


# --- API docs gate -----------------------------------------------------------


@pytest.mark.parametrize(
    ("debug", "environment", "open_"),
    [
        (True, "production", False),
        (False, "production", False),
        (False, "qa", False),
        (True, "development", True),
        (True, "qa", True),
    ],
)
def test_api_docs_gate(debug, environment, open_):
    urls = main_mod.api_docs_urls(Settings(DEBUG=debug, ENVIRONMENT=environment))
    expected = (
        {"docs_url": "/docs", "redoc_url": "/redoc", "openapi_url": "/openapi.json"}
        if open_
        else {"docs_url": None, "redoc_url": None, "openapi_url": None}
    )
    assert urls == expected


# --- ALLOWED_HOSTS parsing ---------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", []),
        ("api.mindqtalent.com", ["api.mindqtalent.com"]),
        (" API.mindqtalent.com , app.mindqtalent.com ", ["api.mindqtalent.com", "app.mindqtalent.com"]),
        ('["api.mindqtalent.com"]', ["api.mindqtalent.com"]),
        ("[]", []),
    ],
)
def test_allowed_hosts_list_parsing(raw, expected):
    assert Settings(ALLOWED_HOSTS=raw).allowed_hosts_list == expected


# --- Trusted host middleware ------------------------------------------------


def _client() -> TestClient:
    async def ok(_request):
        return PlainTextResponse("ok")

    inner = Starlette(
        routes=[
            Route("/health", ok),
            Route("/health/ready", ok),
            Route("/api/v1/thing", ok),
        ]
    )
    wrapped = main_mod.TrustedHostExceptHealthMiddleware(
        inner, allowed_hosts=["api.mindqtalent.com"]
    )
    return TestClient(wrapped)


def test_trusted_host_accepts_listed_host():
    res = _client().get("/api/v1/thing", headers={"host": "api.mindqtalent.com"})
    assert res.status_code == 200


def test_trusted_host_rejects_unlisted_host():
    res = _client().get("/api/v1/thing", headers={"host": "evil.example"})
    assert res.status_code == 400


@pytest.mark.parametrize("path", ["/health", "/health/ready"])
def test_health_probes_pass_on_node_ip(path):
    res = _client().get(path, headers={"host": "172.26.7.203:8000"})
    assert res.status_code == 200


def test_rejected_host_still_gets_cors_headers():
    """Host check sits inside CORS, so the browser can read the 400."""
    from starlette.middleware.cors import CORSMiddleware

    async def ok(_request):
        return PlainTextResponse("ok")

    inner = main_mod.TrustedHostExceptHealthMiddleware(
        Starlette(routes=[Route("/api/v1/thing", ok)]),
        allowed_hosts=["api.mindqtalent.com"],
    )
    outer = CORSMiddleware(
        inner, allow_origins=[PROD_ORIGIN], allow_credentials=True
    )
    res = TestClient(outer).get(
        "/api/v1/thing", headers={"host": "evil.example", "origin": PROD_ORIGIN}
    )
    assert res.status_code == 400
    assert res.headers["access-control-allow-origin"] == PROD_ORIGIN
