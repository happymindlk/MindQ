"""Round-trip counts for the builder's package reads (get_draft, get_admin_package)."""
from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.dialects import postgresql

from app.services.client_package import ClientPackageService


def _package(status: str = "published") -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        corporate_id=uuid.uuid4(),
        title="Suite",
        target_role=None,
        status=status,
        review_token=None,
        description=None,
        is_active=True,
        access_code="ABC123",
        open_time=None,
        close_time=None,
        published_at=None,
        track_secret="secret",
    )


def _sql(call) -> str:
    return str(call.args[0].compile(dialect=postgresql.dialect())).replace("\n", " ")


def _rows(rows):
    result = MagicMock()
    result.all.return_value = rows
    result.one_or_none.return_value = rows[0] if rows else None
    result.scalars.return_value.all.return_value = rows
    return result


@pytest.mark.asyncio
async def test_get_admin_package_loads_package_and_links_together() -> None:
    package = _package("published")
    session = MagicMock()
    session.execute = AsyncMock(side_effect=[_rows([(package, None, None)]), _rows([])])

    detail = await ClientPackageService.get_admin_package(session, package.id)

    assert detail.id == package.id
    assert detail.modules == []
    # Published: package+links, then custom questions; no latest-version lookup.
    assert session.execute.await_count == 2
    first = _sql(session.execute.await_args_list[0])
    assert "LEFT OUTER JOIN package_modules" in first
    assert "LEFT OUTER JOIN global_modules" in first


@pytest.mark.asyncio
async def test_get_admin_package_missing_raises_after_one_query() -> None:
    session = MagicMock()
    session.execute = AsyncMock(return_value=_rows([]))

    with pytest.raises(LookupError):
        await ClientPackageService.get_admin_package(session, uuid.uuid4())
    assert session.execute.await_count == 1


@pytest.mark.asyncio
async def test_get_draft_reads_module_ids_with_the_package() -> None:
    package = _package("draft")
    module_ids = [uuid.uuid4(), uuid.uuid4()]
    session = MagicMock()
    session.execute = AsyncMock(side_effect=[_rows([(package, module_ids)]), _rows([])])

    draft = await ClientPackageService.get_draft(session, package.id)

    assert session.execute.await_count == 2
    assert "array_agg(package_modules.global_module_id ORDER BY package_modules.position)" in _sql(
        session.execute.await_args_list[0]
    )
    assert draft.module_ids == module_ids
    assert draft.module_count == 2


@pytest.mark.asyncio
async def test_get_draft_without_modules_and_missing_package() -> None:
    package = _package("draft")
    session = MagicMock()
    session.execute = AsyncMock(side_effect=[_rows([(package, None)]), _rows([])])
    draft = await ClientPackageService.get_draft(session, package.id)
    assert draft.module_ids == []
    assert draft.module_count == 0

    session.execute = AsyncMock(return_value=_rows([]))
    with pytest.raises(LookupError):
        await ClientPackageService.get_draft(session, uuid.uuid4())
