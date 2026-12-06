"""One active extract_material job per material.

Revision ID: 0017_extract_job_active
Revises: 0016_role_grants
Create Date: 2026-12-06

W3-A D-W3-1/D-W3-2: queued and running are active. The service layer checks
first and returns the existing business error; this partial unique index is the
database concurrency guard. It does not change any existing business row.

Upgrade refuses to run when duplicate active extract jobs already exist. It
never deletes or rewrites rows to make the index fit. Downgrade only drops the
index; it does not alter business data.
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

revision: str = "0017_extract_job_active"
down_revision: str | Sequence[str] | None = "0016_role_grants"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "ux_agent_jobs_extract_target_active"


def _duplicate_active_extract() -> tuple[object, object, int] | None:
    row = (
        op.get_bind()
        .execute(
            text(
                """
                SELECT target_type, target_id, count(*) AS n
                FROM agent_jobs
                WHERE task_type = 'extract_material'
                  AND status IN ('queued', 'running')
                GROUP BY target_type, target_id
                HAVING count(*) > 1
                ORDER BY target_id
                LIMIT 1
                """
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return row["target_type"], row["target_id"], int(row["n"])


def upgrade() -> None:
    duplicate = _duplicate_active_extract()
    if duplicate is not None:
        target_type, target_id, count = duplicate
        raise RuntimeError(
            "0017 refuses to create the active-extract index: duplicate active "
            f"jobs exist for target_type={target_type!r} target_id={target_id!s} "
            f"(count={count}). Resolve the duplicate jobs first; no data was changed."
        )
    op.create_index(
        _INDEX,
        "agent_jobs",
        ["target_type", "target_id"],
        unique=True,
        postgresql_where=text(
            "task_type = 'extract_material' "
            "AND status IN ('queued','running')"
        ),
    )


def downgrade() -> None:
    # No business data is changed. Dropping the guard only relaxes concurrency.
    op.drop_index(_INDEX, table_name="agent_jobs")
