"""Public material representations. Internal storage keys stay out of these models."""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_serializer

from app.modules.archive.models import Material

_OFFSET = timezone(timedelta(hours=8))
IMAGE_STATUS_TEXT = "仅保存，暂不解析"


class JobDTO(BaseModel):
    id: uuid.UUID
    task_type: str
    status: str
    target_type: str
    target_id: uuid.UUID
    attempt: int
    max_attempts: int
    error_code: str | None = None
    error_message: str | None = None
    result_summary: dict[str, Any] | None = None
    replayed: bool
    queued_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    authorized: bool = False
    authorization_generation: str | None = None

    @field_serializer("queued_at", "started_at", "finished_at")
    def _time(self, value: datetime | None) -> str | None:
        if value is None:
            return None
        return _format_time(value)


class MaterialDTO(BaseModel):
    id: uuid.UUID
    plan_id: uuid.UUID
    origin: str
    material_type: str
    original_filename: str
    mime_type: str
    byte_size: int
    parse_status: str
    parse_error: str | None = None
    is_deleted: bool
    latest_job: JobDTO | None = None
    created_at: datetime

    @field_serializer("created_at")
    def _created(self, value: datetime) -> str:
        return _format_time(value)


class MaterialPage(BaseModel):
    items: list[MaterialDTO]
    page: int
    size: int
    total: int


class UploadAccepted(BaseModel):
    material: MaterialDTO
    job: JobDTO | None


class ExtractAccepted(BaseModel):
    job_id: uuid.UUID
    replayed: bool


class ExtractIn(BaseModel):
    """Optional MAT-07 selection for multi-property materials."""

    model_config = ConfigDict(extra="forbid")

    property_id: uuid.UUID | None = None


class LinkIn(BaseModel):
    target_type: str
    target_id: uuid.UUID


class LinkOut(BaseModel):
    id: uuid.UUID
    material_id: uuid.UUID
    target_type: str
    target_id: uuid.UUID
    linked_at: datetime

    @field_serializer("linked_at")
    def _linked(self, value: datetime) -> str:
        return _format_time(value)


class ImpactLink(BaseModel):
    target_type: str
    target_id: uuid.UUID
    label: str | None = None


class AffectedItems(BaseModel):
    will_clear: int
    will_keep: int


class ImpactOut(BaseModel):
    material_id: uuid.UUID
    links: list[ImpactLink]
    affected_items: AffectedItems
    will_clear_assertions: int


class PasteIn(BaseModel):
    content_text: str = Field(min_length=1, max_length=20000)
    original_filename: str | None = Field(default=None, max_length=200)


def material_dto(material: Material, job: JobDTO | None) -> MaterialDTO:
    return MaterialDTO(
        id=material.id,
        plan_id=material.plan_id,
        origin=material.origin,
        material_type=material.material_type,
        original_filename=material.title,
        mime_type=material.mime_type or "",
        byte_size=int(material.byte_size or 0),
        parse_status=material.parse_status,
        parse_error=material.parse_error,
        is_deleted=material.deleted_at is not None,
        latest_job=job,
        created_at=material.created_at,
    )


def job_dto(row: dict[str, Any], *, replayed: bool) -> JobDTO:
    summary = row.get("result_json")
    if summary is not None and not isinstance(summary, dict):
        summary = None
    return JobDTO(
        id=row["id"],
        task_type=row["task_type"],
        status=row["status"],
        target_type=row["target_type"],
        target_id=row["target_id"],
        attempt=row["attempt"],
        max_attempts=row["max_attempts"],
        error_code=row.get("error_code"),
        error_message=row.get("last_error"),
        result_summary=summary,
        replayed=replayed,
        queued_at=row.get("created_at"),
        started_at=row.get("started_at"),
        finished_at=row.get("finished_at"),
        authorized=(
            row.get("authorized_at") is not None
            and row.get("authorized_by") == row.get("user_id")
        ),
        authorization_generation=row.get("authorization_generation"),
    )


def _format_time(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(_OFFSET).isoformat(timespec="seconds")
