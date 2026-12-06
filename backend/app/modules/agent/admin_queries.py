"""Controlled, read-only AgentJob queries for the M12 admin surface.

This module is the only M11 entry point M12 may import. It never filters by
the current user, never returns payload/result_json/last_error, and never
writes, locks, commits, or rolls back. The caller must be the M12 admin
service after ``require_admin``; this module deliberately has no HTTP route.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.checks import JOB_STATUSES, JOB_TASK_TYPES
from app.modules.agent.models import AgentJob


@dataclass(frozen=True)
class AdminJobView:
    """Safe metadata. Content, raw errors and internal worker fields are absent."""

    id: uuid.UUID
    task_type: str
    status: str
    target_type: str
    target_id: uuid.UUID
    attempt: int
    max_attempts: int
    error_code: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


@dataclass(frozen=True)
class AdminJobPage:
    items: tuple[AdminJobView, ...]
    total: int


def _view(row: AgentJob) -> AdminJobView:
    return AdminJobView(
        id=row.id,
        task_type=row.task_type,
        status=row.status,
        target_type=row.target_type,
        target_id=row.target_id,
        attempt=row.attempt,
        max_attempts=row.max_attempts,
        error_code=row.error_code,
        created_at=row.created_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


def _validate_filters(
    status: str | None,
    task_type: str | None,
    page: int,
    size: int,
) -> None:
    if status is not None and status not in JOB_STATUSES:
        raise ValueError("invalid job status")
    if task_type is not None and task_type not in JOB_TASK_TYPES:
        raise ValueError("invalid job task type")
    if page < 1:
        raise ValueError("invalid page")
    if not 1 <= size <= 100:
        raise ValueError("invalid size")


def list_admin_jobs(
    db: Session,
    *,
    status: str | None = None,
    task_type: str | None = None,
    page: int = 1,
    size: int = 20,
) -> AdminJobPage:
    """Return one stable page of safe job metadata.

    HTTP callers must validate parameters first (FastAPI Literal/Query does
    this and returns 422). This function raises ``ValueError`` only when a
    programming caller bypasses that validation.

    The COUNT and page queries are intentionally independent reads. Under
    concurrent Job writes, ``total`` may not equal ``len(items)``; this is the
    accepted monitoring semantics (no extra isolation/locking).
    """

    _validate_filters(status, task_type, page, size)
    filters = []
    if status is not None:
        filters.append(AgentJob.status == status)
    if task_type is not None:
        filters.append(AgentJob.task_type == task_type)

    total = db.scalar(select(func.count()).select_from(AgentJob).where(*filters))
    rows = db.scalars(
        select(AgentJob)
        .where(*filters)
        .order_by(AgentJob.created_at.desc(), AgentJob.id.desc())
        .offset((page - 1) * size)
        .limit(size)
    ).all()
    return AdminJobPage(items=tuple(_view(row) for row in rows), total=int(total or 0))


def count_admin_jobs_by_status(db: Session) -> dict[str, int]:
    """Return a zero-filled count for every existing job status."""

    rows = db.execute(
        select(AgentJob.status, func.count()).group_by(AgentJob.status)
    ).all()
    counts = {status: 0 for status in JOB_STATUSES}
    for status, count in rows:
        if status in counts:
            counts[status] = int(count)
    return counts
