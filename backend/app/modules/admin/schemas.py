"""Pydantic response models for the M12 admin API.

Admin job rows are a deliberate allowlist; they must not reuse the user-facing
JobDTO (which exposes result_summary/error_message).
"""

import uuid
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel, Field, field_serializer

_OFFSET = timezone(timedelta(hours=8))


class MaterialHealthDTO(BaseModel):
    pending: int = Field(ge=0)
    failed: int = Field(ge=0)


class JobHealthDTO(BaseModel):
    queued: int = Field(ge=0)
    running: int = Field(ge=0)
    failed: int = Field(ge=0)
    needs_manual: int = Field(ge=0)


class AdminOverviewDTO(BaseModel):
    plans: int = Field(ge=0)
    properties: int = Field(ge=0)
    materials: MaterialHealthDTO
    jobs: JobHealthDTO


class AdminJobSummaryDTO(BaseModel):
    id: uuid.UUID
    task_type: str
    status: str
    target_type: str
    target_id: uuid.UUID
    attempt: int
    max_attempts: int
    error_code: str | None = None
    error_summary: str | None = None
    queued_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None

    @field_serializer("queued_at", "started_at", "finished_at")
    def _time(self, value: datetime | None) -> str | None:
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(_OFFSET).isoformat(timespec="seconds")


class AdminJobPageDTO(BaseModel):
    items: list[AdminJobSummaryDTO]
    page: int = Field(ge=1)
    size: int = Field(ge=1, le=100)
    total: int = Field(ge=0)
