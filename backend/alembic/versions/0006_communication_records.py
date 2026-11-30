"""Create communication records and immutable versions.

Revision ID: 0006_communication_records
Revises: 0005_parse_status_length
Create Date: 2026-11-30

The version guard is a new function. It uses the same transaction-local
maintenance flag as information history, and its error names this table.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import conv

from app.db.checks import (
    COMMUNICATION_CHANGE_TYPE_CHECK,
    COMMUNICATION_CHANNEL_CHECK,
    COMMUNICATION_CURRENT_VERSION_NO_CHECK,
    COMMUNICATION_VERSION_NO_CHECK,
)

revision: str = "0006_communication_records"
down_revision: str | None = "0005_parse_status_length"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "communication_records",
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
                name="fk_communication_records_property_id_properties",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("counterparty", sa.String(length=120), nullable=True),
        sa.Column("channel", sa.String(length=16), nullable=True),
        sa.Column(
            "current_version_no",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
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
        sa.CheckConstraint(COMMUNICATION_CHANNEL_CHECK, name=conv("ck_communication_records_channel")),
        sa.CheckConstraint(
            COMMUNICATION_CURRENT_VERSION_NO_CHECK,
            name=conv("ck_communication_records_current_version_no"),
        ),
    )
    op.create_index(
        "ix_communication_records_property_id_occurred_at",
        "communication_records",
        ["property_id", sa.text("occurred_at DESC")],
    )
    op.create_table(
        "communication_versions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "record_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "communication_records.id",
                name="fk_communication_versions_record_id_communication_records",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("change_type", sa.String(length=16), nullable=False),
        sa.Column("change_summary", sa.Text(), nullable=True),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                name="fk_communication_versions_created_by_users",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint(
            "record_id",
            "version_no",
            name="uq_communication_versions_record_id_version_no",
        ),
        sa.CheckConstraint(COMMUNICATION_VERSION_NO_CHECK, name=conv("ck_communication_versions_version_no")),
        sa.CheckConstraint(
            COMMUNICATION_CHANGE_TYPE_CHECK,
            name=conv("ck_communication_versions_change_type"),
        ),
    )
    op.create_index(
        "ix_communication_versions_record_id_created_at",
        "communication_versions",
        ["record_id", sa.text("created_at DESC")],
    )
    op.execute(
        """
        CREATE FUNCTION reject_communication_version_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF current_setting('rentmate.history_maintenance', true) IS DISTINCT FROM 'on' THEN
                RAISE EXCEPTION
                    'communication_versions is append-only; % is refused without a transaction-local maintenance flag',
                    TG_OP;
            END IF;
            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_communication_versions_append_only
        BEFORE UPDATE OR DELETE ON communication_versions
        FOR EACH ROW
        EXECUTE FUNCTION reject_communication_version_mutation()
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM source_assertions AS assertion
                WHERE assertion.communication_version_id IS NOT NULL
                  AND NOT EXISTS (
                      SELECT 1
                      FROM communication_versions AS version
                      WHERE version.id = assertion.communication_version_id
                  )
            ) THEN
                RAISE EXCEPTION
                    'source_assertions.communication_version_id has values that do not match communication_versions';
            END IF;
        END
        $$
        """
    )
    op.create_foreign_key(
        "fk_source_assertions_comm_version_id",
        "source_assertions",
        "communication_versions",
        ["communication_version_id"],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_source_assertions_comm_version_id",
        "source_assertions",
        type_="foreignkey",
    )
    op.execute("DROP TRIGGER IF EXISTS trg_communication_versions_append_only ON communication_versions")
    op.execute("DROP FUNCTION IF EXISTS reject_communication_version_mutation()")
    op.drop_table("communication_versions")
    op.drop_table("communication_records")
