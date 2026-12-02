"""In-memory stand-in for ``candidate_sessions`` DB access in endpoint tests.

Only the low-level query helpers are replaced, so the real decision logic in
``open_session`` / ``get_current_candidate`` / logout / reset still runs.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

from app.models.candidate_session import SESSION_ACTIVE
from app.services import candidate_sessions as cs


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class FakeSessionStore:
    rows: dict[UUID, SimpleNamespace] = field(default_factory=dict)
    events: list[dict] = field(default_factory=list)
    live_assessment: bool = False

    def active_for(self, candidate_id: UUID) -> SimpleNamespace | None:
        return next(
            (
                r
                for r in self.rows.values()
                if r.candidate_id == candidate_id and r.session_status == SESSION_ACTIVE
            ),
            None,
        )

    def age(self, session_id: UUID, delta: timedelta) -> None:
        """Pretend the session was last seen ``delta`` ago."""
        row = self.rows[session_id]
        row.last_seen_at = _now() - delta
        row.logged_in_at = min(row.logged_in_at, row.last_seen_at)

    def _close(self, row: SimpleNamespace, status: str, reason: str) -> None:
        row.session_status = status
        row.logout_reason = reason
        row.logged_out_at = max(_now(), row.logged_in_at)


def install_fake_sessions(monkeypatch) -> FakeSessionStore:
    """Patch session helpers everywhere they are imported; return the store."""
    store = FakeSessionStore()

    async def get_active_session(_db, candidate_id, *, for_update=False):
        return store.active_for(candidate_id)

    async def has_live_assessment(_db, _candidate_id):
        return store.live_assessment

    async def session_still_live(_db, session_id):
        row = store.rows[session_id]
        now = _now()
        return row.expires_at > now and now - row.last_seen_at <= timedelta(
            minutes=cs.SESSION_INACTIVITY_MINUTES
        )

    async def close_session(_db, session_id, *, status, reason):
        row = store.rows.get(session_id)
        if row is None or row.session_status != SESSION_ACTIVE:
            return None
        store._close(row, status, reason)
        return row

    async def close_all_for_candidate(_db, candidate_id, *, status, reason):
        count = 0
        for row in store.rows.values():
            if row.candidate_id == candidate_id and row.session_status == SESSION_ACTIVE:
                store._close(row, status, reason)
                count += 1
        return count

    async def insert_session(_db, candidate, *, device_id, ip_hash, ua):
        now = _now()
        row = SimpleNamespace(
            id=uuid4(),
            candidate_id=candidate.id,
            corporate_id=candidate.corporate_id,
            device_id=device_id,
            ip_hash=ip_hash,
            session_status=SESSION_ACTIVE,
            logout_reason=None,
            logged_in_at=now,
            last_seen_at=now,
            logged_out_at=None,
            expires_at=now + timedelta(minutes=240),
            **ua.as_columns(),
        )
        store.rows[row.id] = row
        return row

    async def get_session_state(_db, session_id):
        row = store.rows.get(session_id)
        return None if row is None else (row.candidate_id, row.session_status, row.device_id)

    async def touch_session_throttled(_db, session_id):
        row = store.rows.get(session_id)
        if row is not None and row.session_status == SESSION_ACTIVE:
            row.last_seen_at = _now()
        return True

    async def record_session_event(_db, **kwargs):
        store.events.append(kwargs)
        return SimpleNamespace(**kwargs)

    mod = "app.services.candidate_sessions"
    monkeypatch.setattr(f"{mod}.get_active_session", get_active_session)
    monkeypatch.setattr(f"{mod}.has_live_assessment", has_live_assessment)
    monkeypatch.setattr(f"{mod}._session_still_live", session_still_live)
    monkeypatch.setattr(f"{mod}.close_session", close_session)
    monkeypatch.setattr(f"{mod}._insert_session", insert_session)
    monkeypatch.setattr(f"{mod}.record_session_event", record_session_event)
    monkeypatch.setattr("app.api.v1.candidate.close_session", close_session)
    monkeypatch.setattr("app.api.v1.notifications.close_all_for_candidate", close_all_for_candidate)
    monkeypatch.setattr("app.auth.get_session_state", get_session_state)
    monkeypatch.setattr("app.auth.touch_session_throttled", touch_session_throttled)
    return store
