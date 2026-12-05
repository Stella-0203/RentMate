"""Create M10 comparison tables.

Revision ID: 0014_comparison
Revises: 0013_contract_job_unique
Create Date: 2026-12-04

Five tables from phase-4 §3.9. No idempotency key, no condition column and no
comparison_dimensions.updated_at: those belong to later M10-B work.  The
migration applies app/migrator grants only when those roles already exist;
role bootstrapping is a deployment step, not an implicit superuser shortcut.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import conv

from app.db.checks import (
    COMPARISON_DIMENSION_SOURCE_CHECK,
    COMPARISON_SNAPSHOT_CHECK,
    COMPARISON_SORT_ORDER_CHECK,
)

revision: str = "0014_comparison"
down_revision: str | Sequence[str] | None = "0013_contract_job_unique"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = (
    "comparison_plans",
    "comparison_plan_properties",
    "comparison_dimensions",
    "comparison_results",
    "comparison_summaries",
)


def _role_exists(name: str) -> bool:
    return (
        op.get_bind()
        .execute(text("SELECT 1 FROM pg_roles WHERE rolname = :name"), {"name": name})
        .first()
        is not None
    )


def _apply_roles() -> None:
    bind = op.get_bind()
    if _role_exists("rentmate_migrator"):
        for table in _TABLES:
            bind.execute(text(f"ALTER TABLE {table} OWNER TO rentmate_migrator"))
    if _role_exists("rentmate_app"):
        bind.execute(text("GRANT USAGE ON SCHEMA public TO rentmate_app"))
        bind.execute(
            text(
                "GRANT SELECT, INSERT, UPDATE, DELETE ON "
                "comparison_plans, comparison_plan_properties, comparison_dimensions "
                "TO rentmate_app"
            )
        )
        bind.execute(
            text("GRANT SELECT, INSERT ON comparison_results TO rentmate_app")
        )
        bind.execute(
            text("REVOKE UPDATE, DELETE ON comparison_results FROM rentmate_app")
        )
        bind.execute(
            text(
                "GRANT UPDATE (stale_at, stale_reason) "
                "ON comparison_results TO rentmate_app"
            )
        )
        bind.execute(
            text("GRANT SELECT, INSERT ON comparison_summaries TO rentmate_app")
        )


def upgrade() -> None:
    op.create_table(
        "comparison_plans",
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
                name="fk_comparison_plans_plan_id_rental_plans",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                name="fk_comparison_plans_created_by_users",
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
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_comparison_plans_plan_id_created_at",
        "comparison_plans",
        ["plan_id", sa.text("created_at DESC")],
    )

    op.create_table(
        "comparison_plan_properties",
        sa.Column(
            "comparison_plan_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "comparison_plans.id",
                name="fk_comparison_plan_properties_plan_id_comparison_plans",
                ondelete="CASCADE",
            ),
            primary_key=True,
        ),
        sa.Column(
            "property_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "properties.id",
                name="fk_comparison_plan_properties_property_id_properties",
                ondelete="RESTRICT",
            ),
            primary_key=True,
        ),
        sa.Column(
            "added_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_comparison_plan_properties_property_id",
        "comparison_plan_properties",
        ["property_id"],
    )

    op.create_table(
        "comparison_dimensions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "comparison_plan_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "comparison_plans.id",
                name="fk_comparison_dimensions_plan_id_comparison_plans",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("item_code", sa.String(length=64), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            COMPARISON_DIMENSION_SOURCE_CHECK,
            name=conv("ck_comparison_dimensions_source"),
        ),
        sa.CheckConstraint(
            COMPARISON_SORT_ORDER_CHECK,
            name=conv("ck_comparison_dimensions_sort_order"),
        ),
    )
    op.create_index(
        "ix_comparison_dimensions_plan_id_sort_order",
        "comparison_dimensions",
        ["comparison_plan_id", "sort_order"],
    )

    op.create_table(
        "comparison_results",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "comparison_plan_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "comparison_plans.id",
                name="fk_comparison_results_plan_id_comparison_plans",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                name="fk_comparison_results_created_by_users",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("input_fingerprint", sa.String(length=64), nullable=False),
        sa.Column(
            "snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "snapshot_version",
            sa.SmallInteger(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column("stale_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stale_reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            COMPARISON_SNAPSHOT_CHECK,
            name=conv("ck_comparison_results_snapshot"),
        ),
    )
    op.create_index(
        "ix_comparison_results_plan_id_created_at",
        "comparison_results",
        ["comparison_plan_id", sa.text("created_at DESC")],
    )

    op.create_table(
        "comparison_summaries",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "result_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "comparison_results.id",
                name="fk_comparison_summaries_result_id_comparison_results",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column(
            "agent_job_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "agent_jobs.id",
                name="fk_comparison_summaries_agent_job_id_agent_jobs",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column("summary_text", sa.Text(), nullable=False),
        sa.Column("model", sa.String(length=80), nullable=True),
        sa.Column("prompt_version", sa.String(length=32), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_comparison_summaries_result_id_created_at",
        "comparison_summaries",
        ["result_id", sa.text("created_at DESC")],
    )

    _apply_roles()


def downgrade() -> None:
    op.drop_table("comparison_summaries")
    op.drop_table("comparison_results")
    op.drop_table("comparison_dimensions")
    op.drop_table("comparison_plan_properties")
    op.drop_table("comparison_plans")
