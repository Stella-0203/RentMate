"""Create issue tracking tables and the issue_logs append-only guard.

Revision ID: 0008_issues
Revises: 0007_communication_records
Create Date: 2026-12-01

issue_links.target_id is polymorphic and intentionally has no foreign key.
extracted_claims is a future M07 table; this revision does not create it.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import conv

from app.db.checks import (
    ISSUE_CLOSED_AT_CHECK,
    ISSUE_LINK_TARGET_TYPE_CHECK,
    ISSUE_ORIGIN_CHECK,
    ISSUE_RESOLVED_AT_CHECK,
    ISSUE_STATUS_CHECK,
)

revision: str = "0008_issues"
down_revision: str | None = "0007_communication_records"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "issues",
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
                name="fk_issues_property_id_properties",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "status",
            sa.String(length=24),
            nullable=False,
            server_default=sa.text("'tracking'"),
        ),
        sa.Column("origin", sa.String(length=24), nullable=False),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                name="fk_issues_created_by_users",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint(ISSUE_STATUS_CHECK, name=conv("ck_issues_status")),
        sa.CheckConstraint(ISSUE_ORIGIN_CHECK, name=conv("ck_issues_origin")),
        sa.CheckConstraint(ISSUE_RESOLVED_AT_CHECK, name=conv("ck_issues_resolved_at")),
        sa.CheckConstraint(ISSUE_CLOSED_AT_CHECK, name=conv("ck_issues_closed_at")),
    )
    op.create_index("ix_issues_property_id_status", "issues", ["property_id", "status"])
    op.create_index(
        "ix_issues_property_id_created_at",
        "issues",
        ["property_id", sa.text("created_at DESC")],
    )

    op.create_table(
        "issue_links",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "issue_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "issues.id",
                name="fk_issue_links_issue_id_issues",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("target_type", sa.String(length=24), nullable=False),
        sa.Column("target_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "linked_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(ISSUE_LINK_TARGET_TYPE_CHECK, name=conv("ck_issue_links_target_type")),
        sa.UniqueConstraint(
            "issue_id",
            "target_type",
            "target_id",
            name="uq_issue_links_issue_id_target_type_target_id",
        ),
    )
    op.create_index(
        "ix_issue_links_target_type_target_id",
        "issue_links",
        ["target_type", "target_id"],
    )

    op.create_table(
        "issue_logs",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "issue_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "issues.id",
                name="fk_issue_logs_issue_id_issues",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "actor_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                name="fk_issue_logs_actor_user_id_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_issue_logs_issue_id_created_at",
        "issue_logs",
        ["issue_id", "created_at"],
    )
    op.execute(
        """
        CREATE FUNCTION reject_issue_log_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF current_setting('rentmate.history_maintenance', true) IS DISTINCT FROM 'on' THEN
                RAISE EXCEPTION
                    'issue_logs is append-only; % is refused without a transaction-local maintenance flag',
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
        CREATE TRIGGER trg_issue_logs_append_only
        BEFORE UPDATE OR DELETE ON issue_logs
        FOR EACH ROW
        EXECUTE FUNCTION reject_issue_log_mutation()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_issue_logs_append_only ON issue_logs")
    op.execute("DROP FUNCTION IF EXISTS reject_issue_log_mutation()")
    op.drop_table("issue_logs")
    op.drop_table("issue_links")
    op.drop_table("issues")
