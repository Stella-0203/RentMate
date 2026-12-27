"""Test-only helpers to mark legacy model jobs as explicitly authorized.

Production code never creates authorized Jobs automatically. Legacy tests that
focus on queue/lease/handler behavior mark their synthetic Jobs with the same
authorization columns a real explicit user authorization writes, and pass the
bound user/generation at claim time. Dedicated P3.2-A tests cover the
unauthorized and stale-authorization paths directly.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

TEST_GENERATION = "test-config-generation"
TEST_FINGERPRINT = "a" * 64


def authorize_job(
    session: Session,
    job_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    generation: str = TEST_GENERATION,
) -> None:
    session.execute(
        text(
            """
            UPDATE agent_jobs
            SET authorized_at = COALESCE(authorized_at, now()),
                authorized_by = :user_id,
                authorization_fingerprint = :fingerprint,
                authorization_generation = :generation
            WHERE id = :job_id
            """
        ),
        {
            "job_id": job_id,
            "user_id": user_id,
            "fingerprint": TEST_FINGERPRINT,
            "generation": generation,
        },
    )


def active_scope(
    factory: sessionmaker[Session],
    task_types: Iterable[str],
    *,
    generation: str = TEST_GENERATION,
) -> tuple[uuid.UUID, str]:
    """Return (user_id, generation) for the newest active authorized model job."""

    types = list(task_types)
    session = factory()
    try:
        row = session.execute(
            text(
                """
                SELECT user_id, authorization_generation
                FROM agent_jobs
                WHERE status IN ('queued', 'running')
                  AND task_type = ANY(CAST(:types AS text[]))
                  AND authorized_at IS NOT NULL
                  AND authorized_by = user_id
                  AND authorization_generation IS NOT NULL
                ORDER BY created_at DESC
                LIMIT 1
                """
            ),
            {"types": types},
        ).first()
    finally:
        session.close()
    if row is None:
        raise AssertionError(f"no active authorized job for task types {types!r}")
    return row[0], row[1] if row[1] else generation


def active_scope_or_none(
    factory: sessionmaker[Session],
    task_types: Iterable[str],
    *,
    generation: str = TEST_GENERATION,
) -> tuple[uuid.UUID, str] | None:
    """Like active_scope, but returns None when no active model job remains."""

    types = list(task_types)
    session = factory()
    try:
        row = session.execute(
            text(
                """
                SELECT user_id, authorization_generation
                FROM agent_jobs
                WHERE status IN ('queued', 'running')
                  AND task_type = ANY(CAST(:types AS text[]))
                  AND authorized_at IS NOT NULL
                  AND authorized_by = user_id
                  AND authorization_generation IS NOT NULL
                ORDER BY created_at DESC
                LIMIT 1
                """
            ),
            {"types": types},
        ).first()
    finally:
        session.close()
    if row is None:
        return None
    return row[0], row[1] if row[1] else generation
