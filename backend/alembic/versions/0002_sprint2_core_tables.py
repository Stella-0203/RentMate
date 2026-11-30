"""Create the Sprint 2 requirement, property, material, and link tables.

Revision ID: 0002_sprint2_core_tables
Revises: 0001_sprint0_base
Create Date: 2026-11-29

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import conv

from app.db.checks import (
    MATERIAL_ACTIVE_CONTENT_CHECK,
    MATERIAL_LINK_TARGET_TYPE_CHECK,
    MATERIAL_ORIGIN_CHECK,
    MATERIAL_PARSE_STATUS_CHECK,
    MATERIAL_TOMBSTONE_CONTENT_CHECK,
    MATERIAL_TYPE_CHECK,
    PROPERTY_STATUS_CHECK,
    REQUIREMENT_CONSTRAINT_TYPE_CHECK,
    REQUIREMENT_DELETED_CHECK,
    REQUIREMENT_IMPORTANCE_CHECK,
    REQUIREMENT_STATUS_CHECK,
)

revision: str = "0002_sprint2_core_tables"
down_revision: str | None = "0001_sprint0_base"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "requirements",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "plan_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "rental_plans.id",
                name="fk_requirements_plan_id_rental_plans",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("dimension", sa.String(length=32), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("constraint_type", sa.String(length=16), nullable=False),
        sa.Column("importance", sa.SmallInteger(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'active'")),
        sa.Column("item_code", sa.String(length=64), nullable=True),
        sa.Column("operator", sa.String(length=8), nullable=True),
        sa.Column("value_num", sa.Numeric(precision=14, scale=4), nullable=True),
        sa.Column("value_text", sa.Text(), nullable=True),
        sa.Column("unit", sa.String(length=16), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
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
            REQUIREMENT_CONSTRAINT_TYPE_CHECK,
            name=conv("ck_requirements_constraint_type"),
        ),
        sa.CheckConstraint(REQUIREMENT_IMPORTANCE_CHECK, name=conv("ck_requirements_importance")),
        sa.CheckConstraint(REQUIREMENT_STATUS_CHECK, name=conv("ck_requirements_status")),
        sa.CheckConstraint(REQUIREMENT_DELETED_CHECK, name=conv("ck_requirements_deleted")),
    )
    op.create_index("ix_requirements_plan_id_status", "requirements", ["plan_id", "status"])
    op.create_index("ix_requirements_plan_id_dimension", "requirements", ["plan_id", "dimension"])

    op.create_table(
        "properties",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "plan_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "rental_plans.id",
                name="fk_properties_plan_id_rental_plans",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("source_link", sa.Text(), nullable=True),
        sa.Column("source_channel", sa.String(length=80), nullable=True),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'to_learn'"),
        ),
        sa.Column("note", sa.Text(), nullable=True),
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
        sa.CheckConstraint(PROPERTY_STATUS_CHECK, name=conv("ck_properties_status")),
    )
    op.create_index("ix_properties_plan_id_status", "properties", ["plan_id", "status"])
    op.create_index(
        "ix_properties_plan_id_created_at",
        "properties",
        ["plan_id", sa.text("created_at DESC")],
    )

    op.create_table(
        "materials",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "plan_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "rental_plans.id",
                name="fk_materials_plan_id_rental_plans",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("material_type", sa.String(length=16), nullable=False),
        sa.Column("origin", sa.String(length=24), nullable=False),
        sa.Column("content_text", sa.Text(), nullable=True),
        sa.Column("parsed_text", sa.Text(), nullable=True),
        sa.Column("storage_key", sa.String(length=500), nullable=True),
        sa.Column("mime_type", sa.String(length=120), nullable=True),
        sa.Column("byte_size", sa.BigInteger(), nullable=True),
        sa.Column("checksum_sha256", sa.CHAR(length=64), nullable=True),
        sa.Column(
            "parse_status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("parse_error", sa.Text(), nullable=True),
        sa.Column(
            "uploaded_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", name="fk_materials_uploaded_by_users", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("content_deleted_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint(MATERIAL_TYPE_CHECK, name=conv("ck_materials_material_type")),
        sa.CheckConstraint(MATERIAL_ORIGIN_CHECK, name=conv("ck_materials_origin")),
        sa.CheckConstraint(MATERIAL_PARSE_STATUS_CHECK, name=conv("ck_materials_parse_status")),
        sa.CheckConstraint(MATERIAL_ACTIVE_CONTENT_CHECK, name=conv("ck_materials_active_content")),
        sa.CheckConstraint(
            MATERIAL_TOMBSTONE_CONTENT_CHECK,
            name=conv("ck_materials_tombstone_content"),
        ),
    )
    op.create_index(
        "ix_materials_plan_id_created_at",
        "materials",
        ["plan_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_materials_plan_id_parse_status",
        "materials",
        ["plan_id", "parse_status"],
    )
    op.create_index("ix_materials_checksum_sha256", "materials", ["checksum_sha256"])
    op.create_index(
        "ux_materials_storage_key",
        "materials",
        ["storage_key"],
        unique=True,
        postgresql_where=sa.text("storage_key IS NOT NULL"),
    )

    op.create_table(
        "material_links",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "material_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "materials.id",
                name="fk_material_links_material_id_materials",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("target_type", sa.String(length=24), nullable=False),
        sa.Column("target_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "linked_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                name="fk_material_links_linked_by_users",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column(
            "linked_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("unlinked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.CheckConstraint(
            MATERIAL_LINK_TARGET_TYPE_CHECK,
            name=conv("ck_material_links_target_type"),
        ),
    )
    op.create_index(
        "ux_material_links_active_target",
        "material_links",
        ["material_id", "target_type", "target_id"],
        unique=True,
        postgresql_where=sa.text("unlinked_at IS NULL"),
    )
    op.create_index(
        "ix_material_links_target",
        "material_links",
        ["target_type", "target_id", "unlinked_at"],
    )
    op.create_index(
        "ix_material_links_material_id_unlinked_at",
        "material_links",
        ["material_id", "unlinked_at"],
    )


def downgrade() -> None:
    op.drop_table("material_links")
    op.drop_table("materials")
    op.drop_table("properties")
    op.drop_table("requirements")
