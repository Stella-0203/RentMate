"""Add CMP-07 idempotency fields to comparison_results.

Revision ID: 0015_comparison_idempotency
Revises: 0014_comparison
Create Date: 2026-12-04

0014 intentionally covered only the configuration surface. M10-B now adds
``idempotency_key``/``request_hash`` with a partial unique index and the paired
CHECK. Downgrade refuses when generated results already carry keys, so a
rollback cannot silently lose idempotency identity.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text
from sqlalchemy.sql.elements import conv

from app.db.checks import COMPARISON_IDEMPOTENCY_PAIR_CHECK

revision: str = "0015_comparison_idempotency"
down_revision: str | Sequence[str] | None = "0014_comparison"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "ux_comparison_results_created_by_idempotency_key"
_CHECK = "ck_comparison_results_idempotency_pair"


def upgrade() -> None:
    op.add_column(
        "comparison_results",
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "comparison_results",
        sa.Column("request_hash", sa.String(length=64), nullable=True),
    )
    op.create_check_constraint(
        conv(_CHECK),
        "comparison_results",
        COMPARISON_IDEMPOTENCY_PAIR_CHECK,
    )
    op.create_index(
        _INDEX,
        "comparison_results",
        ["created_by", "idempotency_key"],
        unique=True,
        postgresql_where=text("idempotency_key IS NOT NULL"),
    )


def downgrade() -> None:
    bound = op.get_bind()
    keyed = bound.execute(
        text(
            "SELECT count(*) FROM comparison_results "
            "WHERE idempotency_key IS NOT NULL"
        )
    ).scalar_one()
    if keyed:
        raise RuntimeError(
            "cannot downgrade 0015_comparison_idempotency: "
            "comparison_results contains idempotency keys"
        )
    op.drop_index(_INDEX, table_name="comparison_results")
    op.drop_constraint(conv(_CHECK), "comparison_results", type_="check")
    op.drop_column("comparison_results", "request_hash")
    op.drop_column("comparison_results", "idempotency_key")
