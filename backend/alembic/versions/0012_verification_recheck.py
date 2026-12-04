"""M08 recheck closure state and active-task uniqueness.

Revision ID: 0012_verification_recheck
Revises: 0011_verification
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import conv

from app.db.checks import (
    VERIFICATION_TASK_CLOSED_PAIR_CHECK,
    VERIFICATION_TASK_CLOSED_REASON_CHECK,
    VERIFICATION_TASK_COMPLETED_CLOSED_CHECK,
    VERIFICATION_TASK_SUPERSEDES_SELF_CHECK,
)

revision: str = "0012_verification_recheck"
down_revision: str | Sequence[str] | None = "0011_verification"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "verification_tasks"
_INDEX = "ux_verification_tasks_unfinished_material"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(_TABLE, sa.Column("closed_reason", sa.String(length=32), nullable=True))
    op.add_column(
        _TABLE,
        sa.Column("supersedes_task_id", postgresql.UUID(as_uuid=True), nullable=True),
    )

    op.create_check_constraint(
        conv("ck_verification_tasks_closed_pair"),
        _TABLE,
        VERIFICATION_TASK_CLOSED_PAIR_CHECK,
    )
    op.create_check_constraint(
        conv("ck_verification_tasks_completed_closed"),
        _TABLE,
        VERIFICATION_TASK_COMPLETED_CLOSED_CHECK,
    )
    op.create_check_constraint(
        conv("ck_verification_tasks_closed_reason"),
        _TABLE,
        VERIFICATION_TASK_CLOSED_REASON_CHECK,
    )
    op.create_check_constraint(
        conv("ck_verification_tasks_supersedes_self"),
        _TABLE,
        VERIFICATION_TASK_SUPERSEDES_SELF_CHECK,
    )
    op.create_foreign_key(
        "fk_verification_tasks_supersedes_task_id_verification_tasks",
        _TABLE,
        _TABLE,
        ["supersedes_task_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_unique_constraint(
        "uq_verification_tasks_supersedes_task_id",
        _TABLE,
        ["supersedes_task_id"],
    )

    op.drop_index(_INDEX, table_name=_TABLE)
    op.create_index(
        _INDEX,
        _TABLE,
        ["contract_material_id"],
        unique=True,
        postgresql_where=sa.text("completed_at IS NULL AND closed_at IS NULL"),
    )


def downgrade() -> None:
    # Closed tasks and recheck chains cannot be represented by the old
    # completed_at-only uniqueness rule. Refuse rather than rewrite history.
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM verification_tasks
                WHERE closed_at IS NOT NULL OR supersedes_task_id IS NOT NULL
            ) THEN
                RAISE EXCEPTION
                    'cannot downgrade 0012_verification_recheck while closed '
                    'tasks or recheck history exist';
            END IF;
        END
        $$;
        """
    )
    op.drop_index(_INDEX, table_name=_TABLE)
    op.create_index(
        _INDEX,
        _TABLE,
        ["contract_material_id"],
        unique=True,
        postgresql_where=sa.text("completed_at IS NULL"),
    )
    op.drop_constraint("uq_verification_tasks_supersedes_task_id", _TABLE, type_="unique")
    op.drop_constraint(
        "fk_verification_tasks_supersedes_task_id_verification_tasks",
        _TABLE,
        type_="foreignkey",
    )
    op.drop_constraint(conv("ck_verification_tasks_supersedes_self"), _TABLE, type_="check")
    op.drop_constraint(conv("ck_verification_tasks_closed_reason"), _TABLE, type_="check")
    op.drop_constraint(conv("ck_verification_tasks_completed_closed"), _TABLE, type_="check")
    op.drop_constraint(conv("ck_verification_tasks_closed_pair"), _TABLE, type_="check")
    op.drop_column(_TABLE, "supersedes_task_id")
    op.drop_column(_TABLE, "closed_reason")
    op.drop_column(_TABLE, "closed_at")
