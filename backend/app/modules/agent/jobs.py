"""Queue primitives for agent_jobs. No model calls and no business writes.

Callers own the transaction. These functions flush work on the given session
and do not commit, roll back, or open another session.
"""

import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.modules.agent.models import AgentJob

LEASE = timedelta(minutes=5)
_RENEW_AFTER = timedelta(minutes=2)
_RENEW_EVERY = timedelta(seconds=60)
_BACKOFF_SECONDS = {1: 30, 2: 60}
_LEASE_EXPIRED = "lease expired"

# Agent-2 registers real handlers. Agent-1 leaves this empty, so the worker
# reaps expired leases and does not claim.
_HANDLERS: dict[str, Any] = {}


@dataclass(frozen=True)
class EnqueueResult:
    id: uuid.UUID
    user_id: uuid.UUID
    task_type: str
    target_type: str
    target_id: uuid.UUID
    status: str
    attempt: int
    max_attempts: int
    enqueue_key: str
    plan_id: uuid.UUID | None
    replayed: bool


@dataclass(frozen=True)
class ClaimedJob:
    id: uuid.UUID
    user_id: uuid.UUID
    task_type: str
    target_type: str
    target_id: uuid.UUID
    status: str
    attempt: int
    max_attempts: int
    worker_id: str
    lease_expires_at: datetime
    started_at: datetime
    enqueue_key: str


def registered_task_types() -> tuple[str, ...]:
    return tuple(_HANDLERS)


def enqueue(
    db: Session,
    *,
    task_type: str,
    target_type: str,
    target_id: uuid.UUID,
    user_id: uuid.UUID,
    enqueue_key: str,
    payload: Mapping[str, Any],
) -> EnqueueResult:
    """Insert a job, or return the existing row for this user and enqueue key."""

    inserted_id = db.execute(
        pg_insert(AgentJob)
        .values(
            user_id=user_id,
            task_type=task_type,
            target_type=target_type,
            target_id=target_id,
            enqueue_key=enqueue_key,
            payload=dict(payload),
            status="queued",
            attempt=0,
        )
        .on_conflict_do_nothing(index_elements=[AgentJob.user_id, AgentJob.enqueue_key])
        .returning(AgentJob.id)
    ).scalar_one_or_none()
    row = db.scalar(
        select(AgentJob).where(AgentJob.user_id == user_id, AgentJob.enqueue_key == enqueue_key)
    )
    if row is None:
        raise RuntimeError("enqueue did not find the job row")
    return EnqueueResult(
        id=row.id,
        user_id=row.user_id,
        task_type=row.task_type,
        target_type=row.target_type,
        target_id=row.target_id,
        status=row.status,
        attempt=row.attempt,
        max_attempts=row.max_attempts,
        enqueue_key=row.enqueue_key,
        plan_id=row.plan_id,
        replayed=inserted_id is None,
    )


def claim(
    db: Session,
    worker_id: str,
    task_types: Collection[str],
    now: datetime,
) -> ClaimedJob | None:
    """Claim one queued or expired job of a registered type, or return None."""

    types = tuple(task_types)
    if not types:
        return None
    row = (
        db.execute(
            text(
                """
                UPDATE agent_jobs AS job
                SET status = 'running',
                    worker_id = :worker_id,
                    lease_expires_at = :lease_expires_at,
                    attempt = job.attempt + 1,
                    started_at = :now
                WHERE job.id = (
                    SELECT id
                    FROM agent_jobs
                    WHERE task_type = ANY(CAST(:task_types AS text[]))
                      AND (
                        (status = 'queued' AND (next_attempt_at IS NULL OR next_attempt_at <= :now))
                        OR (
                          status = 'running'
                          AND lease_expires_at < :now
                          AND attempt < max_attempts
                        )
                      )
                    ORDER BY created_at
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
                )
                RETURNING id, user_id, task_type, target_type, target_id, status, attempt,
                          max_attempts, worker_id, lease_expires_at, started_at, enqueue_key
                """
            ),
            {
                "worker_id": worker_id,
                "lease_expires_at": now + LEASE,
                "now": now,
                "task_types": list(types),
            },
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return ClaimedJob(
        id=row["id"],
        user_id=row["user_id"],
        task_type=row["task_type"],
        target_type=row["target_type"],
        target_id=row["target_id"],
        status=row["status"],
        attempt=row["attempt"],
        max_attempts=row["max_attempts"],
        worker_id=row["worker_id"],
        lease_expires_at=row["lease_expires_at"],
        started_at=row["started_at"],
        enqueue_key=row["enqueue_key"],
    )


def reap_expired(db: Session, now: datetime) -> tuple[int, int]:
    """Fail exhausted leases and requeue the ones that can still run.

    Returns ``(failed, requeued)``. Retryable expired jobs go back to
    ``queued`` immediately. This is not the 30/60 second failure backoff.
    """

    failed = db.execute(
        text(
            """
            UPDATE agent_jobs
            SET status = 'failed',
                finished_at = :now,
                worker_id = NULL,
                lease_expires_at = NULL,
                next_attempt_at = NULL,
                last_error = :last_error
            WHERE status = 'running'
              AND lease_expires_at < :now
              AND attempt >= max_attempts
            """
        ),
        {"now": now, "last_error": _LEASE_EXPIRED},
    ).rowcount
    requeued = db.execute(
        text(
            """
            UPDATE agent_jobs
            SET status = 'queued',
                worker_id = NULL,
                lease_expires_at = NULL,
                next_attempt_at = NULL
            WHERE status = 'running'
              AND lease_expires_at < :now
              AND attempt < max_attempts
            """
        ),
        {"now": now},
    ).rowcount
    return int(failed), int(requeued)


def renewal_due(started_at: datetime, now: datetime, last_renewed_at: datetime | None) -> bool:
    """Renew once processing has passed two minutes, then every 60 seconds."""

    if now - started_at < _RENEW_AFTER:
        return False
    if last_renewed_at is None:
        return True
    return now - last_renewed_at >= _RENEW_EVERY


def renew_lease(db: Session, job_id: uuid.UUID, worker_id: str, now: datetime) -> bool:
    """Extend the lease when this worker still owns the running job."""

    found = db.execute(
        text(
            """
            UPDATE agent_jobs
            SET lease_expires_at = :lease_expires_at
            WHERE id = :id AND worker_id = :worker_id AND status = 'running'
            RETURNING id
            """
        ),
        {
            "id": job_id,
            "worker_id": worker_id,
            "lease_expires_at": now + LEASE,
        },
    ).first()
    return found is not None


def renew_if_due(
    db: Session,
    job_id: uuid.UUID,
    worker_id: str,
    started_at: datetime,
    now: datetime,
    last_renewed_at: datetime | None,
) -> datetime | None:
    """Apply the two-minute / 60-second rule. Return the renewal time, or None."""

    if not renewal_due(started_at, now, last_renewed_at):
        return None
    if not renew_lease(db, job_id, worker_id, now):
        return None
    return now


def complete(db: Session, job_id: uuid.UUID, worker_id: str, now: datetime) -> bool:
    """Mark a running job succeeded for this worker. Does not commit."""

    found = db.execute(
        text(
            """
            UPDATE agent_jobs
            SET status = 'succeeded',
                finished_at = :now,
                worker_id = NULL,
                lease_expires_at = NULL
            WHERE id = :id AND worker_id = :worker_id AND status = 'running'
            RETURNING id
            """
        ),
        {"id": job_id, "worker_id": worker_id, "now": now},
    ).first()
    return found is not None


def fail(
    db: Session,
    job_id: uuid.UUID,
    worker_id: str,
    error_code: str,
    last_error: str,
    now: datetime,
) -> bool:
    """Backoff a retryable failure, or finish as failed when attempts are used up.

    The error code is stored as given. This function does not classify model errors.
    """

    locked = (
        db.execute(
            text(
                """
                SELECT attempt, max_attempts
                FROM agent_jobs
                WHERE id = :id AND worker_id = :worker_id AND status = 'running'
                FOR UPDATE
                """
            ),
            {"id": job_id, "worker_id": worker_id},
        )
        .mappings()
        .first()
    )
    if locked is None:
        return False
    delay = _backoff(int(locked["attempt"]), int(locked["max_attempts"]))
    if delay is None:
        db.execute(
            text(
                """
                UPDATE agent_jobs
                SET status = 'failed',
                    finished_at = :now,
                    worker_id = NULL,
                    lease_expires_at = NULL,
                    next_attempt_at = NULL,
                    error_code = :error_code,
                    last_error = :last_error
                WHERE id = :id AND worker_id = :worker_id AND status = 'running'
                """
            ),
            {
                "id": job_id,
                "worker_id": worker_id,
                "now": now,
                "error_code": error_code,
                "last_error": last_error,
            },
        )
    else:
        db.execute(
            text(
                """
                UPDATE agent_jobs
                SET status = 'queued',
                    next_attempt_at = :next_attempt_at,
                    worker_id = NULL,
                    lease_expires_at = NULL,
                    error_code = :error_code,
                    last_error = :last_error
                WHERE id = :id AND worker_id = :worker_id AND status = 'running'
                """
            ),
            {
                "id": job_id,
                "worker_id": worker_id,
                "next_attempt_at": now + delay,
                "error_code": error_code,
                "last_error": last_error,
            },
        )
    return True


def _backoff(attempt: int, max_attempts: int) -> timedelta | None:
    if attempt >= max_attempts:
        return None
    seconds = _BACKOFF_SECONDS.get(attempt)
    if seconds is not None:
        return timedelta(seconds=seconds)
    # Stage 2 §6.5.5: 120s only when more than the default three attempts exist.
    if max_attempts >= 4 and attempt >= 3:
        return timedelta(seconds=120)
    return None

