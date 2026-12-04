"""Create M08 verification tasks and items.

Revision ID: 0011_verification
Revises: 0010_extracted_claims
Create Date: 2026-12-03

The task has no business status column; completed_at derives processing vs
completed. archive_link_status is an explicit link state, separate from
text_match. unlinked_claim_snapshot stores eligible communication claims that
have no exact ten-item code; they are never copied into ten per-item rows.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import conv

from app.db.checks import (
    VERIFICATION_ARCHIVE_LINK_ID_CHECK,
    VERIFICATION_ARCHIVE_LINK_SNAPSHOT_CHECK,
    VERIFICATION_ARCHIVE_LINK_STATUS_CHECK,
    VERIFICATION_DISPOSED_CHECK,
    VERIFICATION_DISPOSITION_CHECK,
    VERIFICATION_FOUND_EXCERPT_CHECK,
    VERIFICATION_ITEM_CODE_CHECK,
    VERIFICATION_TEXT_MATCH_CHECK,
    VERIFICATION_UNLINKED_TEXT_MATCH_CHECK,
)

revision: str = "0011_verification"
down_revision: str | None = "0010_extracted_claims"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "verification_tasks",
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
                name="fk_verification_tasks_property_id_properties",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column(
            "contract_material_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "materials.id",
                name="fk_verification_tasks_contract_material_id_materials",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                name="fk_verification_tasks_created_by_users",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "unlinked_claim_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "unlinked_claim_snapshot_version",
            sa.SmallInteger(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_verification_tasks_property_id_created_at",
        "verification_tasks",
        ["property_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "ux_verification_tasks_unfinished_material",
        "verification_tasks",
        ["contract_material_id"],
        unique=True,
        postgresql_where=sa.text("completed_at IS NULL"),
    )

    op.create_table(
        "verification_items",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "task_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "verification_tasks.id",
                name="fk_verification_items_task_id_verification_tasks",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("item_code", sa.String(length=32), nullable=False),
        sa.Column("found", sa.Boolean(), nullable=False),
        sa.Column("excerpt", sa.Text(), nullable=True),
        sa.Column("locator", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "archive_item_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "information_items.id",
                name="fk_verification_items_archive_item_id_information_items",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column(
            "archive_link_status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'unlinked'"),
        ),
        sa.Column(
            "archive_value_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "claim_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "snapshot_version",
            sa.SmallInteger(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column("text_match", sa.String(length=16), nullable=True),
        sa.Column(
            "disposition",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("manual_excerpt", sa.Text(), nullable=True),
        sa.Column("disposition_note", sa.Text(), nullable=True),
        sa.Column(
            "disposed_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                name="fk_verification_items_disposed_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column("disposed_at", sa.DateTime(timezone=True), nullable=True),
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
            VERIFICATION_ITEM_CODE_CHECK, name=conv("ck_verification_items_item_code")
        ),
        sa.CheckConstraint(
            VERIFICATION_ARCHIVE_LINK_STATUS_CHECK,
            name=conv("ck_verification_items_archive_link_status"),
        ),
        sa.CheckConstraint(
            VERIFICATION_ARCHIVE_LINK_ID_CHECK,
            name=conv("ck_verification_items_archive_link_id"),
        ),
        sa.CheckConstraint(
            VERIFICATION_ARCHIVE_LINK_SNAPSHOT_CHECK,
            name=conv("ck_verification_items_archive_link_snapshot"),
        ),
        sa.CheckConstraint(
            VERIFICATION_UNLINKED_TEXT_MATCH_CHECK,
            name=conv("ck_verification_items_unlinked_text_match"),
        ),
        sa.CheckConstraint(
            VERIFICATION_TEXT_MATCH_CHECK,
            name=conv("ck_verification_items_text_match"),
        ),
        sa.CheckConstraint(
            VERIFICATION_DISPOSITION_CHECK,
            name=conv("ck_verification_items_disposition"),
        ),
        sa.CheckConstraint(
            VERIFICATION_FOUND_EXCERPT_CHECK,
            name=conv("ck_verification_items_found_excerpt"),
        ),
        sa.CheckConstraint(
            VERIFICATION_DISPOSED_CHECK,
            name=conv("ck_verification_items_disposed"),
        ),
        sa.UniqueConstraint(
            "task_id",
            "item_code",
            name="uq_verification_items_task_id_item_code",
        ),
    )
    op.create_index(
        "ix_verification_items_archive_item_id",
        "verification_items",
        ["archive_item_id"],
    )


def downgrade() -> None:
    # Do not drop M08 tables while they contain task or item data. The check
    # runs inside Alembic's transaction, so a refusal leaves schema/data at 0011.
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM verification_tasks)
               OR EXISTS (SELECT 1 FROM verification_items) THEN
                RAISE EXCEPTION
                    'cannot downgrade 0011_verification while verification_tasks '
                    'or verification_items contains data; export or remove '
                    'verification data before downgrading';
            END IF;
        END
        $$;
        """
    )
    op.drop_table("verification_items")
    op.drop_table("verification_tasks")
