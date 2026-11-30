from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel


class CandidateSessionLogItem(BaseModel):
    id: UUID
    corporate_id: UUID
    candidate_id: UUID
    assessment_id: Optional[UUID] = None
    assessment_name: Optional[str] = None
    event_type: str
    occurred_at: datetime
    duration_seconds: Optional[int] = None
    device_id: Optional[str] = None
    browser: Optional[str] = None
    ip_hash: Optional[str] = None
    session_id: Optional[UUID] = None
    device_type: Optional[str] = None
    os_name: Optional[str] = None
    os_version: Optional[str] = None
    browser_name: Optional[str] = None
    browser_version: Optional[str] = None

    model_config = {"from_attributes": True}


class CandidateSessionLogListResponse(BaseModel):
    items: list[CandidateSessionLogItem]


class CandidateSessionItem(BaseModel):
    """One portal login with its lifecycle and parsed device telemetry (UTC)."""

    id: UUID
    candidate_id: UUID
    logged_in_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    logged_out_at: Optional[datetime] = None
    session_status: str
    logout_reason: Optional[str] = None
    device_id: Optional[str] = None
    device_type: Optional[str] = None
    os_name: Optional[str] = None
    os_version: Optional[str] = None
    browser_name: Optional[str] = None
    browser_version: Optional[str] = None
    user_agent: Optional[str] = None

    model_config = {"from_attributes": True}


class CandidateSessionListResponse(BaseModel):
    items: list[CandidateSessionItem]
