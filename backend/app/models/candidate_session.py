import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

# Lifecycle vocab — mirrors the CHECKs in 20261130120000_candidate_sessions_telemetry.sql.
SESSION_ACTIVE = "ACTIVE"
SESSION_LOGGED_OUT = "LOGGED_OUT"
SESSION_EXPIRED = "EXPIRED"
SESSION_ABANDONED = "ABANDONED"
SESSION_SUPERSEDED = "SUPERSEDED"
SESSION_REVOKED = "REVOKED"

REASON_USER_LOGOUT = "USER_LOGOUT"
REASON_TOKEN_EXPIRED = "TOKEN_EXPIRED"
REASON_INACTIVITY = "INACTIVITY"
REASON_NEW_LOGIN = "NEW_LOGIN"
REASON_ADMIN_RESET = "ADMIN_RESET"


class CandidateSession(Base):
    """One candidate portal login; all timestamps come from the DB clock."""

    __tablename__ = "candidate_sessions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    corporate_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("corporates.id", ondelete="CASCADE"), nullable=False
    )
    candidate_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False, index=True
    )
    logged_in_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    logged_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    session_status: Mapped[str] = mapped_column(
        Text, nullable=False, default=SESSION_ACTIVE, server_default=SESSION_ACTIVE
    )
    logout_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    device_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ip_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    user_agent: Mapped[str | None] = mapped_column(Text, nullable=True)
    ua_source: Mapped[str | None] = mapped_column(Text, nullable=True)
    device_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    os_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    os_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    browser_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    browser_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
