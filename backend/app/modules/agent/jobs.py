"""Queue primitives for agent_jobs. No model calls and no business writes.

Callers own the transaction. These functions flush work on the given session
and do not commit, roll back, or open another session.
"""

import uuid
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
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
_CLEANUP_TASK = "cleanup_material_file"
_CANCEL_CODE = "target_invalid"
# The owner may change a running job only while its lease is still strictly in the future.
_OWNED_LEASE = (
    "id = :id AND worker_id = :worker_id AND status = 'running' AND lease_expires_at > :now"
)

# Callers register handlers explicitly. Importing this module adds none.
_HANDLERS: dict[str, Callable[..., Any]] = {}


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


def register_handler(task_type: str, handler: Callable[..., Any]) -> None:
    """Store a task-type handler. A later registration replaces the same type."""

    if not isinstance(task_type, str) or not task_type:
        raise ValueError("task_type must be a non-empty string")
    if not callable(handler):
        raise TypeError("handler must be callable")
    _HANDLERS[task_type] = handler


def get_handler(task_type: str) -> Callable[..., Any] | None:
    """Return the handler for this type, or None when nothing is registered."""

    return _HANDLERS.get(task_type)


def clear_handlers() -> None:
    """Remove every handler. Tests use this so one case cannot claim for another."""

    _HANDLERS.clear()


def load_job_payload(db: Session, job_id: uuid.UUID) -> dict[str, Any]:
    """Read one job payload on the caller's session. Does not commit.

    A missing row raises RuntimeError. Callers must not continue with an
    empty payload in that case. An enqueued empty object is returned as-is.
    """

    row = (
        db.execute(
            text("SELECT payload FROM agent_jobs WHERE id = :id"),
            {"id": job_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise RuntimeError("job payload was not found")
    payload = row["payload"]
    if not isinstance(payload, Mapping):
        raise RuntimeError("job payload was not found")
    return dict(payload)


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
                    started_at = :now,
                    next_attempt_at = NULL,
                    finished_at = NULL,
                    error_code = NULL,
                    last_error = NULL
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


def reap_expired(
    db: Session,
    now: datetime,
    *,
    task_types: Collection[str] | None = None,
    on_terminal_failure: Callable[[Session, ClaimedJob], None] | None = None,
) -> tuple[int, int]:
    """Close exhausted leases and requeue the ones that can still run.

    Returns ``(closed, requeued)``. Retryable expired jobs go back to
    ``queued`` immediately. This is not the 30/60 second failure backoff.
    Exhausted ``cleanup_material_file`` jobs become ``needs_manual``. Every
    other exhausted job becomes ``failed``. ``error_code`` is left untouched.

    ``task_types`` scopes the reap to the task types a caller is about to
    process. Production workers use this so the cleanup iteration cannot
    terminal-fail an extract job before the extract iteration can run its
    business terminal callback. ``on_terminal_failure`` runs in this same
    transaction for exhausted non-cleanup jobs. It must not commit; any
    exception rolls the reaper transaction back.
    """

    params: dict[str, object] = {
        "now": now,
        "last_error": _LEASE_EXPIRED,
        "cleanup_task": _CLEANUP_TASK,
    }
    type_filter = ""
    selected = None if task_types is None else tuple(task_types)
    if selected is not None:
        if not selected:
            return 0, 0
        type_filter = " AND task_type = ANY(CAST(:task_types AS text[]))"
        params["task_types"] = list(selected)

    failed_rows = (
        db.execute(
            text(
                f"""
                UPDATE agent_jobs
                SET status = CASE
                        WHEN task_type = :cleanup_task THEN 'needs_manual'
                        ELSE 'failed'
                    END,
                    finished_at = :now,
                    worker_id = NULL,
                    lease_expires_at = NULL,
                    next_attempt_at = NULL,
                    last_error = :last_error
                WHERE status = 'running'
                  AND lease_expires_at < :now
                  AND attempt >= max_attempts
                  {type_filter}
                RETURNING id, user_id, task_type, target_type, target_id,
                          status, attempt, max_attempts, started_at, enqueue_key
                """
            ),
            params,
        )
        .mappings()
        .all()
    )
    for row in failed_rows:
        if on_terminal_failure is None or row["task_type"] == _CLEANUP_TASK:
            continue
        on_terminal_failure(
            db,
            ClaimedJob(
                id=row["id"],
                user_id=row["user_id"],
                task_type=row["task_type"],
                target_type=row["target_type"],
                target_id=row["target_id"],
                status="failed",
                attempt=row["attempt"],
                max_attempts=row["max_attempts"],
                worker_id="expired",
                lease_expires_at=now,
                started_at=row["started_at"] or now,
                enqueue_key=row["enqueue_key"],
            ),
        )

    requeued = db.execute(
        text(
            f"""
            UPDATE agent_jobs
            SET status = 'queued',
                worker_id = NULL,
                lease_expires_at = NULL,
                next_attempt_at = NULL
            WHERE status = 'running'
              AND lease_expires_at < :now
              AND attempt < max_attempts
              {type_filter}
            """
        ),
        params,
    ).rowcount
    return len(failed_rows), int(requeued)


def utc_now() -> datetime:
    """Current time in UTC. Callers pass this value into lease checks."""

    return datetime.now(timezone.utc)


def renewal_due(started_at: datetime, now: datetime, last_renewed_at: datetime | None) -> bool:
    """Renew once processing has passed two minutes, then every 60 seconds."""

    if now - started_at < _RENEW_AFTER:
        return False
    if last_renewed_at is None:
        return True
    return now - last_renewed_at >= _RENEW_EVERY


def renew_lease(db: Session, job_id: uuid.UUID, worker_id: str, now: datetime) -> bool:
    """Extend the lease when this worker still owns an unexpired running job.

    Returns False when the id, worker, running state, or lease does not match.
    A False result changes nothing. The caller must not continue into a callback.
    """

    found = db.execute(
        text(
            f"""
            UPDATE agent_jobs
            SET lease_expires_at = :lease_expires_at
            WHERE {_OWNED_LEASE}
            RETURNING id
            """
        ),
        {
            "id": job_id,
            "worker_id": worker_id,
            "now": now,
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


def lease_is_current(db: Session, job_id: uuid.UUID, worker_id: str, now: datetime) -> bool:
    """Return whether this worker still owns the running job under a live lease."""

    found = db.execute(
        text(f"SELECT id FROM agent_jobs WHERE {_OWNED_LEASE}"),
        {"id": job_id, "worker_id": worker_id, "now": now},
    ).first()
    return found is not None


def lock_owned_job(db: Session, job_id: uuid.UUID, worker_id: str, now: datetime) -> bool:
    """Lock one owned, unexpired job before a business callback.

    Returns False when the fence fails. The caller must roll back and must not
    write business rows. This function does not commit.
    """

    found = db.execute(
        text(f"SELECT id FROM agent_jobs WHERE {_OWNED_LEASE} FOR UPDATE"),
        {"id": job_id, "worker_id": worker_id, "now": now},
    ).first()
    return found is not None


def complete(db: Session, job_id: uuid.UUID, worker_id: str, now: datetime) -> bool:
    """Mark a running job succeeded for this worker. Does not commit.

    Returns False when the lease has expired or another worker owns the job.
    The caller must roll back the surrounding transaction, including any
    callback writes made on this session.
    """

    found = db.execute(
        text(
            f"""
            UPDATE agent_jobs
            SET status = 'succeeded',
                finished_at = :now,
                worker_id = NULL,
                lease_expires_at = NULL,
                next_attempt_at = NULL,
                error_code = NULL,
                last_error = NULL
            WHERE {_OWNED_LEASE}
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
    *,
    retryable: bool = True,
) -> bool:
    """Backoff a retryable failure, or finish when attempts are used up.

    ``retryable=False`` is terminal immediately, even before max_attempts; it is
    used for permanent model/configuration/auth failures. The error code is
    stored as given. Exhausted ``cleanup_material_file`` jobs become
    ``needs_manual``; every other terminal job becomes ``failed``. Returns
    False when the lease has expired or another worker owns the job.
    """

    locked = (
        db.execute(
            text(
                f"""
                SELECT task_type, attempt, max_attempts
                FROM agent_jobs
                WHERE {_OWNED_LEASE}
                FOR UPDATE
                """
            ),
            {"id": job_id, "worker_id": worker_id, "now": now},
        )
        .mappings()
        .first()
    )
    if locked is None:
        return False
    delay = (
        _backoff(int(locked["attempt"]), int(locked["max_attempts"]))
        if retryable
        else None
    )
    if delay is None:
        terminal = "needs_manual" if locked["task_type"] == _CLEANUP_TASK else "failed"
        db.execute(
            text(
                f"""
                UPDATE agent_jobs
                SET status = :terminal_status,
                    finished_at = :now,
                    worker_id = NULL,
                    lease_expires_at = NULL,
                    next_attempt_at = NULL,
                    error_code = :error_code,
                    last_error = :last_error
                WHERE {_OWNED_LEASE}
                """
            ),
            {
                "id": job_id,
                "worker_id": worker_id,
                "now": now,
                "terminal_status": terminal,
                "error_code": error_code,
                "last_error": last_error,
            },
        )
    else:
        db.execute(
            text(
                f"""
                UPDATE agent_jobs
                SET status = 'queued',
                    next_attempt_at = :next_attempt_at,
                    worker_id = NULL,
                    lease_expires_at = NULL,
                    error_code = :error_code,
                    last_error = :last_error
                WHERE {_OWNED_LEASE}
                """
            ),
            {
                "id": job_id,
                "worker_id": worker_id,
                "now": now,
                "next_attempt_at": now + delay,
                "error_code": error_code,
                "last_error": last_error,
            },
        )
    return True


def cancel(
    db: Session,
    job_id: uuid.UUID,
    worker_id: str,
    now: datetime,
    reason: str,
) -> bool:
    """Cancel a running job this worker still owns under a live lease.

    Does not change ``attempt`` and does not requeue. A terminal job, a queued
    job, an expired lease, or another worker's job returns False and is left
    unchanged. The caller owns the transaction.
    """

    found = db.execute(
        text(
            f"""
            UPDATE agent_jobs
            SET status = 'cancelled',
                finished_at = :now,
                worker_id = NULL,
                lease_expires_at = NULL,
                next_attempt_at = NULL,
                error_code = :error_code,
                last_error = :last_error
            WHERE {_OWNED_LEASE}
            RETURNING id
            """
        ),
        {
            "id": job_id,
            "worker_id": worker_id,
            "now": now,
            "error_code": _CANCEL_CODE,
            "last_error": reason,
        },
    ).first()
    return found is not None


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

