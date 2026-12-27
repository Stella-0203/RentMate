"""Read-only AgentJob queries for API and module boundaries.

Callers own the session and transaction. These queries never lock rows and
never commit or roll back. Contract-task callers decide whether a status is
eligible for recheck; this module only returns persisted metadata.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.agent.models import AgentJob

CONTRACT_TASK_TYPE = "extract_contract_items"
VERIFICATION_TARGET_TYPE = "verification_task"
EXTRACT_TASK_TYPE = "extract_material"
MATERIAL_TARGET_TYPE = "material"


@dataclass(frozen=True)
class JobView:
    id: uuid.UUID
    user_id: uuid.UUID
    task_type: str
    target_type: str
    target_id: uuid.UUID
    status: str
    attempt: int
    max_attempts: int
    error_code: str | None
    last_error: str | None
    result_json: dict[str, Any] | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    authorized_at: datetime | None = None
    authorized_by: uuid.UUID | None = None
    authorization_generation: str | None = None


def _view(row: AgentJob) -> JobView:
    summary = row.result_json if isinstance(row.result_json, dict) else None
    return JobView(
        id=row.id,
        user_id=row.user_id,
        task_type=row.task_type,
        target_type=row.target_type,
        target_id=row.target_id,
        status=row.status,
        attempt=row.attempt,
        max_attempts=row.max_attempts,
        error_code=row.error_code,
        last_error=row.last_error,
        result_json=summary,
        created_at=row.created_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        authorized_at=row.authorized_at,
        authorized_by=row.authorized_by,
        authorization_generation=row.authorization_generation,
    )


def get_owned_job(db: Session, user_id: uuid.UUID, job_id: uuid.UUID) -> JobView | None:
    row = db.scalar(
        select(AgentJob).where(
            AgentJob.id == job_id,
            AgentJob.user_id == user_id,
        )
    )
    return None if row is None else _view(row)


def jobs_for_target(
    db: Session,
    user_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
) -> list[JobView]:
    rows = db.scalars(
        select(AgentJob)
        .where(
            AgentJob.user_id == user_id,
            AgentJob.target_type == target_type,
            AgentJob.target_id == target_id,
        )
        .order_by(AgentJob.created_at.desc(), AgentJob.id.desc())
    )
    return [_view(row) for row in rows]


def contract_jobs_for_task(
    db: Session,
    user_id: uuid.UUID,
    task_id: uuid.UUID,
) -> list[JobView]:
    rows = db.scalars(
        select(AgentJob)
        .where(
            AgentJob.user_id == user_id,
            AgentJob.task_type == CONTRACT_TASK_TYPE,
            AgentJob.target_type == VERIFICATION_TARGET_TYPE,
            AgentJob.target_id == task_id,
        )
        .order_by(AgentJob.created_at.desc(), AgentJob.id.desc())
    )
    return [_view(row) for row in rows]


def job_by_enqueue_key(
    db: Session,
    user_id: uuid.UUID,
    enqueue_key: str,
) -> JobView | None:
    """Return the user-scoped enqueue-key row for caller-side replay checks."""

    row = db.scalar(
        select(AgentJob).where(
            AgentJob.user_id == user_id,
            AgentJob.enqueue_key == enqueue_key,
        )
    )
    return None if row is None else _view(row)


def active_extract_job(
    db: Session,
    user_id: uuid.UUID,
    material_id: uuid.UUID,
) -> JobView | None:
    """Return the single active extract job for one material, if any.

    Active means queued or running. The 0017 partial unique index is the
    database authority; this query is the service-level friendly pre-check.
    """

    row = db.scalar(
        select(AgentJob).where(
            AgentJob.user_id == user_id,
            AgentJob.task_type == EXTRACT_TASK_TYPE,
            AgentJob.target_type == MATERIAL_TARGET_TYPE,
            AgentJob.target_id == material_id,
            AgentJob.status.in_(("queued", "running")),
        )
    )
    return None if row is None else _view(row)


def contract_job_by_enqueue_key(
    db: Session,
    user_id: uuid.UUID,
    enqueue_key: str,
) -> JobView | None:
    row = db.scalar(
        select(AgentJob).where(
            AgentJob.user_id == user_id,
            AgentJob.enqueue_key == enqueue_key,
            AgentJob.task_type == CONTRACT_TASK_TYPE,
        )
    )
    return None if row is None else _view(row)
