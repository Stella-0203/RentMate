"""Widen materials.parse_status so extraction_failed fits.

Revision ID: 0005_parse_status_length
Revises: 0004_history_append_only
Create Date: 2026-11-30

The status value extraction_failed is 18 characters. 0002 created varchar(16).
This revision only changes the column width. It does not add a status or
rewrite 0002.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_parse_status_length"
down_revision: str | None = "0004_history_append_only"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "materials",
        "parse_status",
        existing_type=sa.String(length=16),
        type_=sa.String(length=32),
        existing_nullable=False,
        existing_server_default=sa.text("'pending'"),
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM materials
                WHERE char_length(parse_status) > 16
            ) THEN
                RAISE EXCEPTION
                    'materials.parse_status has values longer than 16 characters';
            END IF;
        END
        $$
        """
    )
    op.alter_column(
        "materials",
        "parse_status",
        existing_type=sa.String(length=32),
        type_=sa.String(length=16),
        existing_nullable=False,
        existing_server_default=sa.text("'pending'"),
    )
