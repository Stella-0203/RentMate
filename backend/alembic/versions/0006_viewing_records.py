"""Create viewing records and append-only observations.

Revision ID: 0006_viewing_records
Revises: 0005_parse_status_length
Create Date: 2026-12-01

M05 production schema. The checklist is a JSONB array on viewing_records;
there is no separate checklist table. Observations are append-only by
application rule and are removed with their viewing record.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import conv

revision: str = "0006_viewing_records"
down_revision: str | None = "0005_parse_status_length"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHECKLIST_ARRAY_CHECK = "jsonb_typeof(checklist) = 'array'"


def upgrade() -> None:
    op.create_table(
        "viewing_records",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "property_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "properties.id",
                name="fk_viewing_records_property_id_properties",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("viewed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.Column(
            "checklist",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("checklist_generated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            CHECKLIST_ARRAY_CHECK,
            name=conv("ck_viewing_records_checklist"),
        ),
    )
    op.create_index(
        "ix_viewing_records_property_id_viewed_at",
        "viewing_records",
        ["property_id", sa.text("viewed_at DESC")],
    )

    op.create_table(
        "viewing_observations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "viewing_record_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "viewing_records.id",
                name="fk_viewing_observations_viewing_record_id_viewing_records",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_viewing_observations_viewing_record_id_observed_at",
        "viewing_observations",
        ["viewing_record_id", "observed_at"],
    )


def downgrade() -> None:
    op.drop_table("viewing_observations")
    op.drop_table("viewing_records")
