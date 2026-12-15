"""HR client portal: token isolation, OTP session exchange, tenant-scoped dashboard."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import jwt
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api.v1.client import router as client_router
from app.auth import (
    CLIENT_AUDIENCE,
    CLIENT_ROLE,
    ClientUserContext,
    SupabaseUserContext,
    get_current_client_user,
    get_current_hr_user,
    get_current_ops_user,
    get_current_supabase_user,
    issue_client_token,
)
from app.config import settings
from app.database import get_db
from app.schemas.client_package import ClientCorporate, ClientDashboardResponse
from app.services.client_package import ClientPackageService, client_status


def _bearer(token: str) -> str:
    return f"Bearer {token}"


def _client_payload(**overrides: object) -> dict:
    now = datetime.now(timezone.utc)
    payload: dict = {
        "sub": str(uuid4()),
        "corporate_id": str(uuid4()),
        "email": "hr@acme.test",
        "role": CLIENT_ROLE,
        "typ": "client",
        "aud": CLIENT_AUDIENCE,
        "iat": now,
        "exp": now + timedelta(minutes=5),
    }
    payload.update(overrides)
    return payload


def _supabase_token(corporate_id: UUID, role: str = "hr") -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": str(uuid4()),
            "aud": "authenticated",
            "email": "hr@acme.test",
            "app_metadata": {"corporate_id": str(corporate_id), "corporate_role": role},
            "iat": now,
            "exp": now + timedelta(minutes=5),
        },
        settings.SUPABASE_JWT_SECRET,
        algorithm="HS256",
    )


def _result(scalar: object = None, rows: list | None = None, scalars: list | None = None):
    res = MagicMock()
    res.scalar_one_or_none.return_value = scalar
    res.all.return_value = rows or []
    res.scalars.return_value.all.return_value = scalars or []
    return res


# ---------------------------------------------------------------------------
# Token issue / verify
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_client_token_round_trip():
    user_id, corp_id = uuid4(), uuid4()
    token, expires_in = issue_client_token(user_id, corp_id, "hr@acme.test")

    ctx = await get_current_client_user(authorization=_bearer(token))

    assert ctx.user_id == user_id
    assert ctx.corporate_id == corp_id
    assert ctx.role == CLIENT_ROLE
    assert expires_in == settings.CLIENT_TOKEN_TTL_MINUTES * 60


@pytest.mark.parametrize(
    "overrides",
    [
        {"exp": datetime.now(timezone.utc) - timedelta(minutes=1)},
        {"aud": "happy-mind-candidate"},
        {"role": "admin"},
        {"typ": "candidate"},
        {"corporate_id": "not-a-uuid"},
    ],
    ids=["expired", "wrong-audience", "wrong-role", "wrong-typ", "bad-corporate"],
)
@pytest.mark.asyncio
async def test_client_token_rejections(overrides: dict):
    token = jwt.encode(_client_payload(**overrides), settings.SECRET_KEY, algorithm="HS256")
    with pytest.raises(HTTPException) as exc:
        await get_current_client_user(authorization=_bearer(token))
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_client_token_signed_with_other_secret_rejected():
    token = jwt.encode(_client_payload(), "attacker-secret-key-32-bytes-long!!", algorithm="HS256")
    with pytest.raises(HTTPException) as exc:
        await get_current_client_user(authorization=_bearer(token))
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_missing_bearer_rejected():
    with pytest.raises(HTTPException) as exc:
        await get_current_client_user(authorization=None)
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_supabase_ops_token_rejected_by_client_dependency():
    token = _supabase_token(uuid4(), role="admin")
    with pytest.raises(HTTPException) as exc:
        await get_current_client_user(authorization=_bearer(token))
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_client_token_rejected_by_ops_and_hr_dependencies():
    token, _ = issue_client_token(uuid4(), uuid4(), "hr@acme.test")
    for dependency in (get_current_hr_user, get_current_ops_user):
        with pytest.raises(HTTPException) as exc:
            await dependency(authorization=_bearer(token))
        assert exc.value.status_code == 401


# ---------------------------------------------------------------------------
# Session exchange
# ---------------------------------------------------------------------------


def _session_app(db_session: AsyncMock) -> TestClient:
    application = FastAPI()
    application.include_router(client_router, prefix="/client")

    async def _db():
        yield db_session

    async def _supabase_user():
        return SupabaseUserContext(user_id=uuid4(), email="hr@acme.test")

    application.dependency_overrides[get_db] = _db
    application.dependency_overrides[get_current_supabase_user] = _supabase_user
    return TestClient(application)


@pytest.fixture(autouse=True)
def _no_rate_limit():
    with patch("app.api.v1.client.enforce_rate_limit"):
        yield


def test_session_exchange_without_membership_is_403():
    db = AsyncMock()
    db.execute.return_value = _result(scalar=None)

    res = _session_app(db).post("/client/auth/session")

    assert res.status_code == 403
    assert "not registered" in res.json()["detail"]


def test_session_exchange_rejects_ops_role():
    db = AsyncMock()
    db.execute.return_value = _result(
        scalar=SimpleNamespace(corporate_id=uuid4(), role="admin")
    )

    res = _session_app(db).post("/client/auth/session")

    assert res.status_code == 403
    assert "admin portal" in res.json()["detail"]


@pytest.mark.asyncio
async def test_session_exchange_issues_tenant_locked_client_token():
    corp_id = uuid4()
    db = AsyncMock()
    db.execute.side_effect = [
        _result(scalar=SimpleNamespace(corporate_id=corp_id, role="hr")),
        _result(
            scalar=SimpleNamespace(id=corp_id, name="Acme", logo_url="https://cdn/logo.png")
        ),
    ]

    res = _session_app(db).post("/client/auth/session")

    assert res.status_code == 200
    body = res.json()
    assert body["corporate"] == {
        "id": str(corp_id),
        "name": "Acme",
        "logo_url": "https://cdn/logo.png",
    }
    ctx = await get_current_client_user(authorization=_bearer(body["access_token"]))
    assert ctx.corporate_id == corp_id


# ---------------------------------------------------------------------------
# Dashboard + report routes
# ---------------------------------------------------------------------------


def _client_app(corporate_id: UUID, db_session: AsyncMock | None = None) -> TestClient:
    application = FastAPI()
    application.include_router(client_router, prefix="/client")

    async def _db():
        yield db_session or AsyncMock()

    async def _client_user():
        return ClientUserContext(user_id=uuid4(), corporate_id=corporate_id)

    application.dependency_overrides[get_db] = _db
    application.dependency_overrides[get_current_client_user] = _client_user
    return TestClient(application)


def test_dashboard_uses_token_corporate_id():
    corp_id = uuid4()
    seen: dict = {}

    async def _dashboard(_session, corporate_id):
        seen["corporate_id"] = corporate_id
        return ClientDashboardResponse(
            corporate=ClientCorporate(id=corporate_id, name="Acme"), packages=[]
        )

    with patch(
        "app.api.v1.client.ClientPackageService.get_client_dashboard", new=_dashboard
    ):
        res = _client_app(corp_id).get("/client/dashboard")

    assert res.status_code == 200
    assert seen["corporate_id"] == corp_id
    assert res.json()["packages"] == []


def test_dashboard_requires_client_token():
    application = FastAPI()
    application.include_router(client_router, prefix="/client")
    res = TestClient(application).get(
        "/client/dashboard",
        headers={"Authorization": _bearer(_supabase_token(uuid4()))},
    )
    assert res.status_code == 401


def test_cross_tenant_report_data_is_404():
    db = AsyncMock()
    db.execute.return_value = _result(scalar=None)
    build = AsyncMock()

    with patch("app.api.v1.client.build_technical_report_data", new=build):
        res = _client_app(uuid4(), db).get(f"/client/candidates/{uuid4()}/report-data")

    assert res.status_code == 404
    build.assert_not_awaited()
    stmt = str(db.execute.await_args.args[0])
    assert "candidates.corporate_id" in stmt


# ---------------------------------------------------------------------------
# Status mapping + service aggregation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("completed", "total", "logged_in", "expected"),
    [
        (0, 3, False, "invited"),
        (0, 3, True, "in_progress"),
        (1, 3, False, "in_progress"),
        (3, 3, False, "completed"),
        (4, 3, True, "completed"),
        (0, 0, False, "invited"),
        (0, 0, True, "in_progress"),
    ],
)
def test_client_status_mapping(completed, total, logged_in, expected):
    assert client_status(completed=completed, total=total, logged_in=logged_in) == expected


@pytest.mark.parametrize(
    ("completed", "total", "logged_in", "running", "expected"),
    [
        (5, 7, True, False, "incomplete"),
        (0, 7, False, False, "incomplete"),
        (7, 7, True, False, "completed"),
        # A timed module still counting down keeps the candidate In Progress.
        (5, 7, True, True, "in_progress"),
        (0, 0, True, False, "in_progress"),
    ],
)
def test_client_status_after_deadline(completed, total, logged_in, running, expected):
    assert (
        client_status(
            completed=completed,
            total=total,
            logged_in=logged_in,
            deadline_passed=True,
            has_running_timer=running,
        )
        == expected
    )


@pytest.mark.asyncio
async def test_get_client_dashboard_groups_and_scopes_by_tenant():
    corp_id = uuid4()
    pkg_full, pkg_empty = uuid4(), uuid4()
    cand_done, cand_new = uuid4(), uuid4()

    corporate = SimpleNamespace(id=corp_id, name="Acme", logo_url=None)
    deadline = datetime(2026, 10, 30, 23, 59, tzinfo=timezone.utc)
    packages = [
        SimpleNamespace(
            id=pkg_full,
            title="Backend",
            access_code="ABC123",
            target_role="Engineer",
            close_time=deadline,
        ),
        SimpleNamespace(
            id=pkg_empty,
            title="Design",
            access_code="XYZ789",
            target_role=None,
            close_time=None,
        ),
    ]
    candidates = [
        SimpleNamespace(
            id=cand_done, package_id=pkg_full, full_name="Ada", email="ada@x.test",
            logged_in_at=datetime.now(timezone.utc),
        ),
        SimpleNamespace(
            id=cand_new, package_id=pkg_full, full_name="Bob", email="bob@x.test",
            logged_in_at=None,
        ),
    ]

    db = AsyncMock()
    db.execute.side_effect = [
        _result(scalar=corporate),
        _result(scalars=packages),
        _result(scalars=candidates),
        _result(rows=[(pkg_full, 2)]),
        # Per-candidate aggregates: one grouped query
        # (id, completed, technical avg, last completed_at, evaluated).
        _result(rows=[
            (cand_done, 2, 82.5, datetime.now(timezone.utc) - timedelta(minutes=1), False),
            (cand_new, 0, None, None, False),
        ]),
        # Module progress: one combined query.
        _result(rows=[]),
        # Report readiness: AI synthesis rows for report-eligible candidates.
        _result(rows=[(cand_done, "ok", datetime.now(timezone.utc))]),
    ]

    out = await ClientPackageService.get_client_dashboard(db, corp_id)

    statements = [str(call.args[0]) for call in db.execute.await_args_list]
    assert "packages.corporate_id" in statements[1]
    assert "packages.status" in statements[1]
    assert "candidates.corporate_id" in statements[2]

    by_id = {p.id: p for p in out.packages}
    full = by_id[pkg_full]
    assert full.total_invited == 2
    assert full.total_completed == 1
    assert full.close_time == deadline
    assert full.candidate_path == "/portal?code=ABC123"
    rows = {c.candidate_id: c for c in full.candidates}
    assert rows[cand_done].status == "completed"
    assert rows[cand_done].raw_score == 82.5
    assert rows[cand_done].report_path == f"/client/candidates/{cand_done}"
    assert rows[cand_done].report_status == "ready"
    assert rows[cand_new].report_status is None
    # Deadline (30 Oct) has passed and Bob never started: Incomplete 0/2,
    # with no report because nothing was finalized.
    assert full.deadline_passed is True
    assert full.total_incomplete == 1
    assert rows[cand_new].status == "incomplete"
    assert rows[cand_new].report_available is False
    assert rows[cand_new].report_path is None

    empty = by_id[pkg_empty]
    assert empty.total_invited == 0
    assert empty.close_time is None
    assert empty.candidates == []


def _module_rows(cand_id, pkg_id, close_time, modules, progress, answered):
    """Flatten fixtures into ``load_module_progress``'s single-query rows."""
    by_id = {p.assessment_id: p for p in progress}
    rows = []
    for m in modules:
        p = by_id.get(m.id)
        rows.append(SimpleNamespace(
            candidate_id=cand_id, assessment_id=m.id, package_id=pkg_id,
            title=m.title, position=m.position, total_questions=m.total_questions,
            status=p.status if p else None,
            expires_at=p.expires_at if p else None,
            completed_at=p.completed_at if p else None,
            overtime=p.overtime if p else False,
            answered=answered.get(m.id, 0),
            close_time=close_time,
            db_now=datetime.now(timezone.utc),
        ))
    return rows


@pytest.mark.asyncio
async def test_get_client_dashboard_incomplete_after_deadline_has_report_and_modules(
    monkeypatch,
):
    """5/7 after the deadline: Incomplete, report downloadable, per-module counts."""
    from app.services import report_readiness

    healed: list = []

    async def _heal(cid, *_a, **_k):
        healed.append(cid)
        return True

    monkeypatch.setattr(report_readiness, "heal_report_synthesis", _heal)
    corp_id, pkg_id, cand_id = uuid4(), uuid4(), uuid4()
    deadline = datetime.now(timezone.utc) - timedelta(hours=2)
    start = deadline - timedelta(days=1)
    modules = [
        SimpleNamespace(id=uuid4(), package_id=pkg_id, title=f"M{i}", position=i, total_questions=10)
        for i in range(7)
    ]
    progress = [
        SimpleNamespace(
            candidate_id=cand_id, assessment_id=m.id, status="COMPLETED",
            expires_at=start + timedelta(hours=1), completed_at=start, overtime=False,
        )
        for m in modules[:4]
    ] + [
        # Time-up: finalized by the expiry sweep at its timer deadline.
        SimpleNamespace(
            candidate_id=cand_id, assessment_id=modules[4].id, status="COMPLETED",
            expires_at=start, completed_at=start, overtime=False,
        )
    ]
    db = AsyncMock()
    db.execute.side_effect = [
        _result(scalar=SimpleNamespace(id=corp_id, name="Acme", logo_url=None)),
        _result(scalars=[SimpleNamespace(
            id=pkg_id, title="Suite", access_code="SUITE1", target_role=None, close_time=deadline,
        )]),
        _result(scalars=[SimpleNamespace(
            id=cand_id, package_id=pkg_id, full_name="Ada", email="ada@x.test",
            logged_in_at=start,
        )]),
        _result(rows=[(pkg_id, 7)]),
        _result(rows=[(cand_id, 5, None, None, False)]),
        _result(rows=_module_rows(cand_id, pkg_id, deadline, modules, progress,
                                  {m.id: 10 for m in modules[:4]} | {modules[4].id: 7})),
        # Report readiness: no synthesis row yet.
        _result(rows=[]),
    ]

    out = await ClientPackageService.get_client_dashboard(db, corp_id)

    (pkg,) = out.packages
    (row,) = pkg.candidates
    assert row.status == "incomplete"
    assert (row.completed_assessments, row.total_assessments) == (5, 7)
    assert row.report_available is True
    # Deadline passed 2h ago and no synthesis landed: stalled, so synthesis is
    # re-queued automatically and the row keeps reading "generating".
    assert row.report_status == "generating"
    assert healed == [cand_id]
    assert row.report_path == f"/client/candidates/{cand_id}"
    assert pkg.total_completed == 0 and pkg.total_incomplete == 1
    statuses = [m.status for m in row.assessments]
    assert statuses == ["completed"] * 4 + ["time_up", "not_started", "not_started"]
    assert (row.assessments[4].answered_questions, row.assessments[4].total_questions) == (7, 10)
    assert row.assessments[6].answered_questions == 0


@pytest.mark.asyncio
async def test_get_client_dashboard_without_packages_skips_candidate_queries():
    corp_id = uuid4()
    db = AsyncMock()
    db.execute.side_effect = [
        _result(scalar=SimpleNamespace(id=corp_id, name="Acme", logo_url=None)),
        _result(scalars=[]),
    ]

    out = await ClientPackageService.get_client_dashboard(db, corp_id)

    assert out.packages == []
    assert db.execute.await_count == 2


@pytest.mark.asyncio
async def test_get_client_dashboard_missing_corporate_raises():
    db = AsyncMock()
    db.execute.return_value = _result(scalar=None)
    with pytest.raises(LookupError):
        await ClientPackageService.get_client_dashboard(db, uuid4())


@pytest.mark.asyncio
async def test_candidate_aggregates_uses_two_round_trips_without_eval_payload():
    """Per-candidate metrics come from one grouped query; payload JSONB stays in Postgres."""
    from sqlalchemy.dialects import postgresql

    from app.services.client_package import _candidate_aggregates

    pkg_id, done_id, idle_id, eval_id = uuid4(), uuid4(), uuid4(), uuid4()
    finished = datetime(2026, 11, 1, tzinfo=timezone.utc)
    candidates = [
        SimpleNamespace(id=cid, package_id=pkg_id) for cid in (done_id, idle_id, eval_id)
    ]
    db = AsyncMock()
    db.execute.side_effect = [
        _result(rows=[(pkg_id, 3)]),
        _result(rows=[
            (done_id, 3, Decimal("82.5"), finished, False),
            (idle_id, 0, None, None, False),
            (eval_id, 1, None, finished, True),
        ]),
    ]

    agg = await _candidate_aggregates(db, candidates)

    assert db.execute.await_count == 2
    assert agg.assessment_counts == {pkg_id: 3}
    assert agg.completed == {done_id: 3, eval_id: 1}
    assert agg.avg_score == {done_id: 82.5}
    assert agg.completed_at == {done_id: finished, eval_id: finished}
    assert agg.evaluated == frozenset({eval_id})

    sql = str(
        db.execute.await_args_list[1].args[0].compile(dialect=postgresql.dialect())
    ).lower()
    assert "candidate_evaluations.payload," not in sql
    assert "select candidate_evaluations.id" not in sql
    assert "filter (where" in sql
    assert "exists (select" in sql
    assert "group by candidates.id" in sql


@pytest.mark.asyncio
async def test_candidate_aggregates_without_candidates_skips_progress_query():
    from app.services.client_package import _candidate_aggregates

    pkg_id = uuid4()
    db = AsyncMock()
    db.execute.side_effect = [_result(rows=[(pkg_id, 2)])]

    agg = await _candidate_aggregates(db, [], [pkg_id])

    assert db.execute.await_count == 1
    assert agg.assessment_counts == {pkg_id: 2}
    assert agg.completed == {}
