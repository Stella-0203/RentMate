"""One extract_contract_items Job per verification task.

Revision ID: 0013_contract_job_unique
Revises: 0012_verification_recheck
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013_contract_job_unique"
down_revision: str | Sequence[str] | None = "0012_verification_recheck"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "ux_agent_jobs_contract_target"


def upgrade() -> None:
    op.create_index(
        _INDEX,
        "agent_jobs",
        ["target_type", "target_id"],
        unique=True,
        postgresql_where=sa.text("task_type = 'extract_contract_items'"),
    )


def downgrade() -> None:
    op.drop_index(_INDEX, table_name="agent_jobs")
