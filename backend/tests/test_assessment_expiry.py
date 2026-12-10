"""Server-side auto-submit for timed assessments past their deadline."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.exceptions import AssessmentAlreadySubmittedError
from app.services.assessment_expiry import (
    finalize_expired_assessment,
    finalize_expired_assessments,
    finalize_one_expired,
    list_expired_in_progress,
)
from app.services.runner_payload import STRICT_GRACE_SECONDS

NOW = datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _no_portal_session(monkeypatch):
    """Mock sessions script ``execute`` results; skip the telemetry lookup."""
    monkeypatch.setattr(
        "app.services.assessment_expiry.session_for_event", AsyncMock(return_value=None)
    )


@pytest.fixture
def real_answer_counts():
    """Opt out of ``_no_answer_counts`` to exercise the real count query."""


@pytest.fixture(autouse=True)
def _no_answer_counts(request, monkeypatch):
    """Scripted ``execute`` sequences don't include the metadata count query."""
    if "real_answer_counts" in request.fixturenames:
        return
    monkeypatch.setattr(
        "app.services.assessment_expiry._answer_counts", AsyncMock(return_value=None)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answered", "total", "all_answered", "status"),
    [(32, 32, True, "completed"), (20, 32, False, "time_up")],
)
async def test_auto_submit_logs_answer_completeness(
    real_answer_counts, monkeypatch, caplog, answered, total, all_answered, status
):
    """Timer auto-submit records whether every question was answered (32/32)."""
    completed = SimpleNamespace(started_at=NOW, completed_at=NOW, server_duration_seconds=60)
    monkeypatch.setattr(
        "app.services.assessment_expiry.CandidateService.submit_test",
        AsyncMock(return_value=(completed, False, "", "IPIP-IPC")),
    )
    monkeypatch.setattr("app.services.assessment_expiry.record_session_event", AsyncMock())
    counts = MagicMock()
    counts.one_or_none.return_value = (total, answered)
    session = AsyncMock()
    session.execute = AsyncMock(return_value=counts)
    candidate = SimpleNamespace(id=uuid4(), corporate_id=uuid4())

    with caplog.at_level("INFO", logger="app.assessment_expiry"):
        assert await finalize_one_expired(session, candidate=candidate, assessment_id=uuid4())

    line = next(r.getMessage() for r in caplog.records if "assessment_auto_submitted" in r.getMessage())
    assert f"answered={answered} total={total}" in line
    assert f"all_answered={all_answered}" in line
    assert f"status={status}" in line


@pytest.mark.asyncio
async def test_auto_submit_metadata_failure_never_blocks_finalize(real_answer_counts, monkeypatch):
    completed = SimpleNamespace(started_at=NOW, completed_at=NOW, server_duration_seconds=60)
    monkeypatch.setattr(
        "app.services.assessment_expiry.CandidateService.submit_test",
        AsyncMock(return_value=(completed, False, "", "IPIP-IPC")),
    )
    record = AsyncMock()
    monkeypatch.setattr("app.services.assessment_expiry.record_session_event", record)
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=RuntimeError("db down"))
    candidate = SimpleNamespace(id=uuid4(), corporate_id=uuid4())

    assert await finalize_one_expired(session, candidate=candidate, assessment_id=uuid4())
    record.assert_awaited_once()


@pytest.mark.asyncio
async def test_module_timeout_inherits_portal_session_telemetry(monkeypatch):
    """Worker-written MODULE_TIMEOUT rows carry the session id + device telemetry."""
    started = NOW - timedelta(minutes=10)
    portal = SimpleNamespace(
        id=uuid4(),
        device_id="dev-1",
        ip_hash="a" * 64,
        user_agent="Mozilla/5.0 ...",
        ua_source="header",
        device_type="desktop",
        os_name="Windows",
        os_version="11",
        browser_name="Chrome",
        browser_version="131.0.0",
    )
    lookup = AsyncMock(return_value=portal)
    monkeypatch.setattr("app.services.assessment_expiry.session_for_event", lookup)
    completed = SimpleNamespace(
        started_at=started, completed_at=NOW, server_duration_seconds=600
    )
    monkeypatch.setattr(
        "app.services.assessment_expiry.CandidateService.submit_test",
        AsyncMock(return_value=(completed, False, "", "Timed Module")),
    )
    added: list = []
    session = AsyncMock()
    session.add = added.append
    candidate = SimpleNamespace(id=uuid4(), corporate_id=uuid4())

    assert await finalize_one_expired(session, candidate=candidate, assessment_id=uuid4())

    lookup.assert_awaited_once_with(session, candidate.id, started)
    (row,) = added
    assert row.event_type == "MODULE_TIMEOUT"
    assert row.session_id == portal.id
    assert row.device_id == "dev-1"
    assert row.ip_hash == portal.ip_hash
    assert row.browser == portal.user_agent  # raw UA kept so the row can be re-parsed
    assert (row.device_type, row.os_name, row.os_version) == ("desktop", "Windows", "11")
    assert (row.browser_name, row.browser_version) == ("Chrome", "131.0.0")
    assert row.occurred_at == NOW and row.occurred_at.tzinfo is not None


def _assessment(*, duration_seconds=180):
    return SimpleNamespace(
        id=uuid4(),
        duration_seconds=duration_seconds,
        time_limit_minutes=None,
        title="Timed Module",
        scoring_profile=None,
        questions=[],
    )


def _progress(*, started_seconds_ago, status="IN_PROGRESS", duration_seconds=180):
    started = NOW - timedelta(seconds=started_seconds_ago)
    return SimpleNamespace(
        id=uuid4(),
        candidate_id=uuid4(),
        assessment_id=uuid4(),
        status=status,
        started_at=started,
        expires_at=started + timedelta(seconds=duration_seconds),
        completed_at=None,
    )


def _result_all(rows, *, db_now=NOW):
    """Mock result; ``.all()`` rows carry the selected DB ``now()`` (P2-05)."""
    result = MagicMock()
    result.all.return_value = [
        (*r, db_now) if isinstance(r, tuple) and len(r) == 2 else r for r in rows
    ]
    result.scalars.return_value.all.return_value = [
        r[0] if isinstance(r, tuple) else r for r in rows
    ]
    return result


def _title_result(title: str = "Timed Module"):
    result = MagicMock()
    result.scalar_one_or_none.return_value = title
    result.first.return_value = (title,)
    return result


def _session_with_effects(*effects) -> AsyncMock:
    """Async session that also accepts session-log writes after finalize."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=list(effects))
    session.add = MagicMock()
    session.commit = AsyncMock()
    session.refresh = AsyncMock()
    return session


def _completed_progress(assessment_id, *, completed_at, started_at=None):
    return SimpleNamespace(
        status="COMPLETED",
        assessment_id=assessment_id,
        completed_at=completed_at,
        started_at=started_at,
        server_duration_seconds=None,
    )


@pytest.mark.asyncio
async def test_list_expired_in_progress_filters_by_display_deadline():
    """Display deadline (no grace) marks the attempt expired for server finalize."""
    expired_progress = _progress(started_seconds_ago=181)
    live_progress = _progress(started_seconds_ago=30)
    expired_assessment = _assessment()
    live_assessment = _assessment()
    expired_progress.assessment_id = expired_assessment.id
    live_progress.assessment_id = live_assessment.id

    session = AsyncMock()
    session.execute = AsyncMock(
        return_value=_result_all(
            [
                (expired_progress, expired_assessment),
                (live_progress, live_assessment),
            ]
        )
    )

    found = await list_expired_in_progress(session, now=NOW)

    assert len(found) == 1
    assert found[0][0] is expired_progress


@pytest.mark.asyncio
async def test_list_expired_does_not_wait_for_grace_window():
    """Server finalize runs at display expiry, not write-lock (+grace)."""
    # 5s past display deadline but still inside the 30s grace window.
    progress = _progress(started_seconds_ago=180 + 5)
    assessment = _assessment()
    progress.assessment_id = assessment.id
    assert 5 < STRICT_GRACE_SECONDS

    session = AsyncMock()
    session.execute = AsyncMock(return_value=_result_all([(progress, assessment)]))

    found = await list_expired_in_progress(session, now=NOW)
    assert len(found) == 1


@pytest.mark.asyncio
async def test_finalize_expired_transitions_and_enqueues_scoring(monkeypatch):
    assessment = _assessment(duration_seconds=60)
    progress = _progress(started_seconds_ago=500, duration_seconds=60)
    progress.assessment_id = assessment.id
    candidate = SimpleNamespace(
        id=progress.candidate_id,
        corporate_id=uuid4(),
        package_id=uuid4(),
        deleted_at=None,
    )

    session = _session_with_effects(
        _result_all([(progress, assessment)]),
        MagicMock(
            scalars=MagicMock(
                return_value=MagicMock(all=MagicMock(return_value=[candidate]))
            )
        ),
    )

    submit = AsyncMock(
        return_value=(
            _completed_progress(
                assessment.id,
                completed_at=progress.expires_at,
                started_at=progress.started_at,
            ),
            False,
            "",
            assessment.title,
        )
    )
    enqueue = AsyncMock()
    monkeypatch.setattr(
        "app.services.assessment_expiry.CandidateService.submit_test",
        submit,
    )
    monkeypatch.setattr(
        "app.services.assessment_expiry.enqueue_finalize_and_score_ai",
        enqueue,
    )

    finalized = await finalize_expired_assessments(session, now=NOW, enqueue=True)

    assert finalized == [(candidate.id, assessment.id)]
    submit.assert_awaited_once()
    assert submit.await_args.kwargs.get("completed_at") == progress.expires_at
    enqueue.assert_awaited_once_with(candidate.id, assessment.id)


@pytest.mark.asyncio
async def test_finalize_expired_assessment_scoped_to_candidate(monkeypatch):
    assessment = _assessment(duration_seconds=60)
    progress = _progress(started_seconds_ago=500, duration_seconds=60)
    progress.assessment_id = assessment.id
    candidate = SimpleNamespace(
        id=progress.candidate_id,
        corporate_id=uuid4(),
        package_id=uuid4(),
        deleted_at=None,
    )

    session = _session_with_effects(
        _result_all([(progress, assessment)]),
        MagicMock(scalar_one_or_none=MagicMock(return_value=candidate)),
    )
    submit = AsyncMock(
        return_value=(
            _completed_progress(
                assessment.id,
                completed_at=progress.expires_at,
                started_at=progress.started_at,
            ),
            False,
            "",
            assessment.title,
        )
    )
    enqueue = AsyncMock()
    monkeypatch.setattr(
        "app.services.assessment_expiry.CandidateService.submit_test",
        submit,
    )
    monkeypatch.setattr(
        "app.services.assessment_expiry.enqueue_finalize_and_score_ai",
        enqueue,
    )

    finalized = await finalize_expired_assessment(
        session, candidate.id, now=NOW, enqueue=True
    )

    assert finalized == [(candidate.id, assessment.id)]
    enqueue.assert_awaited_once()


@pytest.mark.asyncio
async def test_finalize_expired_is_idempotent_when_already_completed(monkeypatch):
    assessment = _assessment(duration_seconds=60)
    progress = _progress(started_seconds_ago=500, duration_seconds=60)
    progress.assessment_id = assessment.id
    candidate = SimpleNamespace(
        id=progress.candidate_id,
        corporate_id=uuid4(),
        package_id=uuid4(),
        deleted_at=None,
    )

    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[
            _result_all([(progress, assessment)]),
            MagicMock(
                scalars=MagicMock(
                    return_value=MagicMock(all=MagicMock(return_value=[candidate]))
                )
            ),
        ]
    )

    submit = AsyncMock(side_effect=AssessmentAlreadySubmittedError())
    enqueue = AsyncMock()
    monkeypatch.setattr(
        "app.services.assessment_expiry.CandidateService.submit_test",
        submit,
    )
    monkeypatch.setattr(
        "app.services.assessment_expiry.enqueue_finalize_and_score_ai",
        enqueue,
    )

    finalized = await finalize_expired_assessments(session, now=NOW, enqueue=True)

    assert finalized == []
    enqueue.assert_not_awaited()


@pytest.mark.asyncio
async def test_finalize_one_expired_returns_false_on_race():
    session = AsyncMock()
    with patch(
        "app.services.assessment_expiry.CandidateService.submit_test",
        new=AsyncMock(side_effect=AssessmentAlreadySubmittedError()),
    ):
        claimed = await finalize_one_expired(
            session,
            candidate=SimpleNamespace(id=uuid4(), corporate_id=uuid4()),
            assessment_id=uuid4(),
        )
    assert claimed is False


@pytest.mark.asyncio
async def test_concurrent_finalize_calls_remain_idempotent(monkeypatch):
    """Second concurrent call loses the race and does not double-enqueue."""
    assessment = _assessment(duration_seconds=60)
    progress = _progress(started_seconds_ago=500, duration_seconds=60)
    progress.assessment_id = assessment.id
    candidate = SimpleNamespace(
        id=progress.candidate_id,
        corporate_id=uuid4(),
        package_id=uuid4(),
        deleted_at=None,
    )

    session = _session_with_effects(
        _result_all([(progress, assessment)]),
        MagicMock(
            scalars=MagicMock(
                return_value=MagicMock(all=MagicMock(return_value=[candidate]))
            )
        ),
        _result_all([(progress, assessment)]),
        MagicMock(
            scalars=MagicMock(
                return_value=MagicMock(all=MagicMock(return_value=[candidate]))
            )
        ),
    )

    submit = AsyncMock(
        side_effect=[
            (
                _completed_progress(
                    assessment.id,
                    completed_at=progress.expires_at,
                    started_at=progress.started_at,
                ),
                False,
                "",
                assessment.title,
            ),
            AssessmentAlreadySubmittedError(),
        ]
    )
    enqueue = AsyncMock()
    monkeypatch.setattr(
        "app.services.assessment_expiry.CandidateService.submit_test",
        submit,
    )
    monkeypatch.setattr(
        "app.services.assessment_expiry.enqueue_finalize_and_score_ai",
        enqueue,
    )

    first = await finalize_expired_assessments(session, now=NOW)
    second = await finalize_expired_assessments(session, now=NOW)

    assert first == [(candidate.id, assessment.id)]
    assert second == []
    assert enqueue.await_count == 1


@pytest.mark.asyncio
async def test_finalize_expired_twice_stays_idempotent(monkeypatch):
    """Second sweep finds nothing once status is COMPLETED."""
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_result_all([]))

    enqueue = AsyncMock()
    monkeypatch.setattr(
        "app.services.assessment_expiry.enqueue_finalize_and_score_ai",
        enqueue,
    )

    first = await finalize_expired_assessments(session, now=NOW)
    second = await finalize_expired_assessments(session, now=NOW)

    assert first == []
    assert second == []
    enqueue.assert_not_awaited()
