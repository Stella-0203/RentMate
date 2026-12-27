"""M11 Job read API. Query code owns no lifecycle writes."""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, field_serializer
from sqlalchemy.orm import Session

from app.db.checks import JOB_TARGET_TYPES
from app.db.session import commit_or_compensate, get_db
from app.modules.agent import ai_service
from app.modules.agent.queries import JobView, get_owned_job, jobs_for_target
from app.modules.identity.api import get_current_user
from app.modules.identity.schemas import CurrentUser
from app.modules.identity.sessions import CSRF_COOKIE, CSRF_HEADER, csrf_matches
from app.shared.errors import AppError

router = APIRouter(prefix="/jobs", tags=["jobs"])
_OFFSET = timezone(timedelta(hours=8))
_INVALID = "请求参数不正确"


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
    replayed: bool = False
    queued_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    authorized: bool = False
    authorization_generation: str | None = None

    @field_serializer("queued_at", "started_at", "finished_at")
    def _time(self, value: datetime | None) -> str | None:
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(_OFFSET).isoformat(timespec="seconds")


class JobList(BaseModel):
    items: list[JobDTO]


def job_dto(row: JobView) -> JobDTO:
    return JobDTO(
        id=row.id,
        task_type=row.task_type,
        status=row.status,
        target_type=row.target_type,
        target_id=row.target_id,
        attempt=row.attempt,
        max_attempts=row.max_attempts,
        error_code=row.error_code,
        error_message=row.last_error,
        result_summary=row.result_json,
        replayed=False,
        queued_at=row.created_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        authorized=(
            row.authorized_at is not None and row.authorized_by == row.user_id
        ),
        authorization_generation=row.authorization_generation,
    )


class JobAuthorizationOut(BaseModel):
    job_id: uuid.UUID
    task_type: str
    authorized: bool
    replayed: bool
    authorized_at: datetime


@router.post("/{job_id}/authorize", response_model=JobAuthorizationOut)
async def authorize_job(
    job_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> JobAuthorizationOut:
    if not csrf_matches(request.headers.get(CSRF_HEADER), request.cookies.get(CSRF_COOKIE)):
        raise AppError("CSRF_INVALID", "跨站请求校验失败")
    result = ai_service.authorize_job(
        db,
        request.app.state.settings,
        user,
        job_id,
    )
    commit_or_compensate(db, request)
    return JobAuthorizationOut(
        job_id=result.job_id,
        task_type=result.task_type,
        authorized=True,
        replayed=result.replayed,
        authorized_at=result.authorized_at,
    )


@router.get("/{job_id}", response_model=JobDTO)
async def get_job(
    job_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> JobDTO:
    row = get_owned_job(db, user.id, job_id)
    if row is None:
        raise AppError("OVERREACH", "资源不存在")
    return job_dto(row)


@router.get("", response_model=JobList)
async def list_jobs(
    target_type: str,
    target_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> JobList:
    if target_type not in JOB_TARGET_TYPES:
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[{"field": "target_type", "issue": "invalid"}],
        )
    return JobList(
        items=[
            job_dto(row)
            for row in jobs_for_target(db, user.id, target_type, target_id)
        ]
    )
