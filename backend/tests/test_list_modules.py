"""ClientPackageService.list_modules: newest version per lineage, chosen in SQL."""
from __future__ import annotations

import re
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.dialects import postgresql

from app.services.client_package import ClientPackageService


def _session(rows: list) -> MagicMock:
    result = MagicMock()
    result.scalars.return_value.all.return_value = rows
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    return session


def _module(**overrides) -> SimpleNamespace:
    module_id = uuid.uuid4()
    base = dict(
        id=module_id,
        slug="numerical",
        title="Numerical",
        description=None,
        module_kind="technical",
        assessment_category=None,
        time_limit_minutes=20,
        duration_seconds=None,
        timer_mode="flexible",
        shuffle_questions=False,
        show_top_disclaimer=False,
        top_disclaimer_text=None,
        show_confidentiality_notice=False,
        confidentiality_notice_text=None,
        status="published",
        version=2,
        lineage_id=module_id,
        position=1,
        is_active=True,
        questions=[
            {"id": "q1", "facet": "Speed", "options": [{"id": "a"}]},
            {"id": "q2", "evaluated_competency": "Accuracy"},
        ],
    )
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.mark.asyncio
async def test_list_modules_picks_newest_version_per_lineage_in_sql() -> None:
    session = _session([])

    await ClientPackageService.list_modules(session)

    # Literal binds + collapsed whitespace: bind-parameter names and line
    # breaks differ between SQLAlchemy releases.
    compiled = session.execute.call_args[0][0].compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
    )
    sql = re.sub(r"\s+", " ", str(compiled))
    assert session.execute.await_count == 1
    assert "DISTINCT ON (coalesce(global_modules.lineage_id, global_modules.id))" in sql
    assert re.search(
        r"ORDER BY coalesce\(global_modules\.lineage_id, global_modules\.id\), "
        r"coalesce\(global_modules\.version, 1\) DESC",
        sql,
    )
    assert "global_modules.is_active IS true" in sql
    assert "global_modules.status = 'published'" in sql
    assert re.search(
        r"ORDER BY \w+\.module_kind, \w+\.position, \w+\.title$", sql.strip()
    )


@pytest.mark.asyncio
async def test_list_modules_maps_rows_without_sharing_question_dicts() -> None:
    row = _module()
    session = _session([row])

    [item] = await ClientPackageService.list_modules(session)

    assert item.id == row.id
    assert item.version == 2
    assert item.question_count == 2
    assert item.facet_count == 2
    assert item.questions == row.questions
    item.questions[0]["facet"] = "Changed"
    assert row.questions[0]["facet"] == "Speed"


@pytest.mark.asyncio
async def test_list_modules_keeps_sql_order_and_tolerates_bad_questions() -> None:
    first = _module(title="A", questions=None)
    second = _module(title="B", module_kind="psychometric")
    session = _session([first, second])

    items = await ClientPackageService.list_modules(session)

    assert [i.title for i in items] == ["A", "B"]
    assert items[0].questions == []
    assert items[0].question_count == 0
