"""Create information items, assertions, history, and difference records.

Revision ID: 0003_information_items
Revises: 0002_sprint2_core_tables
Create Date: 2026-11-29

Communication, viewing, and extracted-claim foreign keys are omitted.
Those target tables are not in this revision.

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import conv

from app.db.checks import (
    ASSERTION_CARRIER_CHECK,
    ASSERTION_CONTENT_CHECK,
    ASSERTION_EXCERPT_CHECK,
    ASSERTION_REVISION_CHECK,
    ASSERTION_SOURCE_STATUS_CHECK,
    ASSERTION_SOURCE_TYPE_CHECK,
    DIFFERENCE_OPEN_CHECK,
    DIFFERENCE_RESOLUTION_CHECK,
    DIFFERENCE_ROLE_CHECK,
    DIFFERENCE_STATUS_CHECK,
    HISTORY_ACTOR_CHECK,
    HISTORY_EVENT_CHECK,
    ITEM_BASELINE_VALUE_CHECK,
    ITEM_CONFIRMED_BASELINE_CHECK,
    ITEM_CONFIRM_STATUS_CHECK,
    ITEM_EXCLUDED_PRIOR_CHECK,
    ITEM_EXCLUSION_STATUS_CHECK,
    ITEM_GROUP_CHECK,
    ITEM_PENDING_BASELINE_CHECK,
    ITEM_VALUE_CHECK,
)

revision: str = "0003_information_items"
down_revision: str | None = "0002_sprint2_core_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "information_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "property_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("properties.id", name="fk_information_items_property_id_properties", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("item_code", sa.String(length=64), nullable=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("nature", sa.String(length=32), nullable=False),
        sa.Column("unit", sa.String(length=16), nullable=True),
        sa.Column("condition_label", sa.String(length=200), nullable=True),
        sa.Column("group_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("value_text", sa.Text(), nullable=True),
        sa.Column("value_num", sa.Numeric(precision=14, scale=4), nullable=True),
        sa.Column("value_bool", sa.Boolean(), nullable=True),
        sa.Column("baseline_value_text", sa.Text(), nullable=True),
        sa.Column("baseline_value_num", sa.Numeric(precision=14, scale=4), nullable=True),
        sa.Column("baseline_value_bool", sa.Boolean(), nullable=True),
        sa.Column("baseline_assertion_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("confirm_status", sa.String(length=16), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("status_before_exclusion", sa.String(length=16), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("excluded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(ITEM_CONFIRM_STATUS_CHECK, name=conv("ck_information_items_confirm_status")),
        sa.CheckConstraint(ITEM_EXCLUSION_STATUS_CHECK, name=conv("ck_information_items_exclusion_status")),
        sa.CheckConstraint(ITEM_PENDING_BASELINE_CHECK, name=conv("ck_information_items_pending_baseline")),
        sa.CheckConstraint(ITEM_CONFIRMED_BASELINE_CHECK, name=conv("ck_information_items_confirmed_baseline")),
        sa.CheckConstraint(ITEM_EXCLUDED_PRIOR_CHECK, name=conv("ck_information_items_excluded_prior")),
        sa.CheckConstraint(ITEM_GROUP_CHECK, name=conv("ck_information_items_group")),
        sa.CheckConstraint(ITEM_VALUE_CHECK, name=conv("ck_information_items_value")),
        sa.CheckConstraint(ITEM_BASELINE_VALUE_CHECK, name=conv("ck_information_items_baseline_value")),
    )
    op.create_index(
        "ix_information_items_property_id_confirm_status",
        "information_items",
        ["property_id", "confirm_status"],
    )
    op.create_index("ix_information_items_property_id_category", "information_items", ["property_id", "category"])
    op.create_index("ix_information_items_property_id_group_id", "information_items", ["property_id", "group_id"])
    op.create_index("ix_information_items_property_id_item_code", "information_items", ["property_id", "item_code"])

    op.create_table(
        "source_assertions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "item_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "information_items.id",
                name="fk_source_assertions_item_id_information_items",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("source_type", sa.String(length=24), nullable=False),
        sa.Column(
            "material_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("materials.id", name="fk_source_assertions_material_id_materials", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("communication_version_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("viewing_observation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("excerpt", sa.Text(), nullable=True),
        sa.Column("locator", postgresql.JSONB(), nullable=True),
        sa.Column("content_text", sa.Text(), nullable=True),
        sa.Column("content_num", sa.Numeric(precision=14, scale=4), nullable=True),
        sa.Column("content_bool", sa.Boolean(), nullable=True),
        sa.Column("unit", sa.String(length=16), nullable=True),
        sa.Column("condition_label", sa.String(length=200), nullable=True),
        sa.Column("source_status", sa.String(length=16), nullable=False, server_default=sa.text("'available'")),
        sa.Column("asserted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column(
            "asserted_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", name="fk_source_assertions_asserted_by_users", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "agent_job_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "agent_jobs.id",
                name="fk_source_assertions_agent_job_id_agent_jobs",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column("origin_claim_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("revision_of", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("superseded_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("dedupe_key", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(ASSERTION_SOURCE_TYPE_CHECK, name=conv("ck_source_assertions_source_type")),
        sa.CheckConstraint(ASSERTION_SOURCE_STATUS_CHECK, name=conv("ck_source_assertions_source_status")),
        sa.CheckConstraint(ASSERTION_CARRIER_CHECK, name=conv("ck_source_assertions_carrier")),
        sa.CheckConstraint(ASSERTION_EXCERPT_CHECK, name=conv("ck_source_assertions_excerpt")),
        sa.CheckConstraint(ASSERTION_CONTENT_CHECK, name=conv("ck_source_assertions_content")),
        sa.CheckConstraint(ASSERTION_REVISION_CHECK, name=conv("ck_source_assertions_revision")),
        sa.UniqueConstraint("id", "item_id", name="uq_source_assertions_id_item_id"),
        sa.UniqueConstraint("dedupe_key", name="uq_source_assertions_dedupe_key"),
    )
    op.create_index(
        "ux_source_assertions_origin_claim_id",
        "source_assertions",
        ["origin_claim_id"],
        unique=True,
        postgresql_where=sa.text("origin_claim_id IS NOT NULL"),
    )
    op.create_index("ix_source_assertions_item_id_source_status", "source_assertions", ["item_id", "source_status"])
    op.create_index("ix_source_assertions_material_id", "source_assertions", ["material_id"])
    op.create_index(
        "ix_source_assertions_communication_version_id",
        "source_assertions",
        ["communication_version_id"],
    )
    op.create_index("ix_source_assertions_viewing_observation_id", "source_assertions", ["viewing_observation_id"])
    op.create_index("ix_source_assertions_agent_job_id", "source_assertions", ["agent_job_id"])
    op.create_index("ix_source_assertions_superseded_by", "source_assertions", ["superseded_by"])
    op.create_foreign_key(
        "fk_source_assertions_revision_of_source_assertions",
        "source_assertions",
        "source_assertions",
        ["revision_of"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_source_assertions_superseded_by_source_assertions",
        "source_assertions",
        "source_assertions",
        ["superseded_by"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_information_items_baseline_assertion",
        "information_items",
        "source_assertions",
        ["baseline_assertion_id", "id"],
        ["id", "item_id"],
        deferrable=True,
        initially="DEFERRED",
    )

    op.create_table(
        "difference_records",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "item_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "information_items.id",
                name="fk_difference_records_item_id_information_items",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'open'")),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "resolved_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", name="fk_difference_records_resolved_by_users", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("resolution_type", sa.String(length=24), nullable=True),
        sa.Column("resolution_note", sa.Text(), nullable=True),
        sa.Column(
            "originating_job_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "agent_jobs.id",
                name="fk_difference_records_originating_job_id_agent_jobs",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(DIFFERENCE_STATUS_CHECK, name=conv("ck_difference_records_status")),
        sa.CheckConstraint(DIFFERENCE_RESOLUTION_CHECK, name=conv("ck_difference_records_resolution_type")),
        sa.CheckConstraint(DIFFERENCE_OPEN_CHECK, name=conv("ck_difference_records_open")),
        sa.UniqueConstraint("id", "item_id", name="uq_difference_records_id_item_id"),
    )
    op.create_index(
        "ux_difference_records_open_item",
        "difference_records",
        ["item_id"],
        unique=True,
        postgresql_where=sa.text("status = 'open'"),
    )
    op.create_index("ix_difference_records_item_id_status", "difference_records", ["item_id", "status"])

    op.create_table(
        "information_history",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "item_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "information_items.id",
                name="fk_information_history_item_id_information_items",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column(
            "actor_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", name="fk_information_history_actor_user_id_users", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("actor_type", sa.String(length=16), nullable=False),
        sa.Column("before_value", postgresql.JSONB(), nullable=True),
        sa.Column("after_value", postgresql.JSONB(), nullable=True),
        sa.Column("before_status", sa.String(length=16), nullable=True),
        sa.Column("after_status", sa.String(length=16), nullable=True),
        sa.Column(
            "related_assertion_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "source_assertions.id",
                name="fk_information_history_related_assertion_id_source_assertions",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column(
            "related_difference_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "difference_records.id",
                name="fk_information_history_related_difference_id_difference_records",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(HISTORY_EVENT_CHECK, name=conv("ck_information_history_event_type")),
        sa.CheckConstraint(HISTORY_ACTOR_CHECK, name=conv("ck_information_history_actor_type")),
    )
    op.create_index(
        "ix_information_history_item_id_created_at",
        "information_history",
        ["item_id", sa.text("created_at DESC")],
    )

    op.create_table(
        "difference_record_assertions",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("difference_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("item_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("assertion_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(DIFFERENCE_ROLE_CHECK, name=conv("ck_difference_record_assertions_role")),
        sa.UniqueConstraint(
            "difference_id",
            "assertion_id",
            name="uq_difference_record_assertions_difference_id_assertion_id",
        ),
        sa.ForeignKeyConstraint(
            ["difference_id", "item_id"],
            ["difference_records.id", "difference_records.item_id"],
            name="fk_difference_record_assertions_difference_item",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["assertion_id", "item_id"],
            ["source_assertions.id", "source_assertions.item_id"],
            name="fk_difference_record_assertions_assertion_item",
        ),
    )
    op.create_index(
        "ix_difference_record_assertions_assertion_id",
        "difference_record_assertions",
        ["assertion_id"],
    )


def downgrade() -> None:
    op.drop_table("difference_record_assertions")
    op.drop_table("information_history")
    op.drop_table("difference_records")
    op.drop_constraint(
        "fk_information_items_baseline_assertion",
        "information_items",
        type_="foreignkey",
    )
    op.drop_table("source_assertions")
    op.drop_table("information_items")
