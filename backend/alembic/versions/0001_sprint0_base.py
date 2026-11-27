"""Create the Sprint 0 users, sessions, plans, and job tables.

Revision ID: 0001_sprint0_base
Revises:
Create Date: 2026-11-27

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import conv

from app.db.checks import (
    JOB_ATTEMPT_CHECK,
    JOB_RUNNING_LEASE_CHECK,
    JOB_STATUS_CHECK,
    JOB_TARGET_TYPE_CHECK,
    JOB_TASK_TARGET_CHECK,
    JOB_TASK_TYPE_CHECK,
    JOB_TERMINAL_FINISHED_CHECK,
    USER_ROLE_CHECK,
    USER_STATUS_CHECK,
)

revision: str = "0001_sprint0_base"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("display_name", sa.String(length=80), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False, server_default=sa.text("'user'")),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'active'")),
        sa.Column("session_version", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint(USER_ROLE_CHECK, name=conv("ck_users_role")),
        sa.CheckConstraint(USER_STATUS_CHECK, name=conv("ck_users_status")),
    )
    op.create_index("ux_users_email_lower", "users", [sa.text("lower(email)")], unique=True)
    op.create_index("ix_users_role_status", "users", ["role", "status"])

    op.create_table(
        "user_sessions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", name="fk_user_sessions_user_id_users", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("refresh_token_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("session_version", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("user_agent", sa.String(length=300), nullable=True),
        sa.Column("ip_hash", sa.CHAR(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("refresh_token_hash", name="uq_user_sessions_refresh_token_hash"),
    )
    op.create_index("ix_user_sessions_user_id_expires_at", "user_sessions", ["user_id", "expires_at"])
    op.create_index(
        "ix_user_sessions_expires_at_active",
        "user_sessions",
        ["expires_at"],
        postgresql_where=sa.text("revoked_at IS NULL"),
    )

    op.create_table(
        "rental_plans",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", name="fk_rental_plans_user_id_users", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("target_city", sa.String(length=80), nullable=True),
        sa.Column("target_area", sa.String(length=120), nullable=True),
        sa.Column("expected_start_date", sa.Date(), nullable=True),
        sa.Column("expected_end_date", sa.Date(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("is_demo", sa.Boolean(), nullable=False, server_default=sa.text("false")),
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
        "ix_rental_plans_user_id_created_at",
        "rental_plans",
        ["user_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_rental_plans_user_id_demo",
        "rental_plans",
        ["user_id"],
        postgresql_where=sa.text("is_demo = true"),
    )

    op.create_table(
        "agent_jobs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", name="fk_agent_jobs_user_id_users", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "plan_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "rental_plans.id",
                name="fk_agent_jobs_plan_id_rental_plans",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column("task_type", sa.String(length=32), nullable=False),
        sa.Column("target_type", sa.String(length=24), nullable=False),
        sa.Column("target_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'queued'")),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default=sa.text("3")),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("worker_id", sa.String(length=64), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("error_code", sa.String(length=32), nullable=True),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("result_json", postgresql.JSONB(), nullable=True),
        sa.Column("enqueue_key", sa.String(length=200), nullable=False),
        sa.Column("prompt_version", sa.String(length=32), nullable=True),
        sa.Column("model", sa.String(length=80), nullable=True),
        sa.Column("tokens_in", sa.Integer(), nullable=True),
        sa.Column("tokens_out", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(JOB_TASK_TYPE_CHECK, name=conv("ck_agent_jobs_task_type")),
        sa.CheckConstraint(JOB_TARGET_TYPE_CHECK, name=conv("ck_agent_jobs_target_type")),
        sa.CheckConstraint(JOB_STATUS_CHECK, name=conv("ck_agent_jobs_status")),
        sa.CheckConstraint(JOB_TASK_TARGET_CHECK, name=conv("ck_agent_jobs_task_target")),
        sa.CheckConstraint(JOB_ATTEMPT_CHECK, name=conv("ck_agent_jobs_attempts")),
        sa.CheckConstraint(JOB_RUNNING_LEASE_CHECK, name=conv("ck_agent_jobs_running_lease")),
        sa.CheckConstraint(JOB_TERMINAL_FINISHED_CHECK, name=conv("ck_agent_jobs_terminal_finished")),
        sa.UniqueConstraint("user_id", "enqueue_key", name="uq_agent_jobs_user_id_enqueue_key"),
    )
    op.create_index(
        "ix_agent_jobs_user_id_created_at",
        "agent_jobs",
        ["user_id", sa.text("created_at DESC")],
    )
    op.create_index("ix_agent_jobs_target", "agent_jobs", ["target_type", "target_id"])
    op.create_index(
        "ix_agent_jobs_queued",
        "agent_jobs",
        ["status", "next_attempt_at"],
        postgresql_where=sa.text("status = 'queued'"),
    )
    op.create_index(
        "ix_agent_jobs_running",
        "agent_jobs",
        ["status", "lease_expires_at"],
        postgresql_where=sa.text("status = 'running'"),
    )


def downgrade() -> None:
    op.drop_table("agent_jobs")
    op.drop_table("rental_plans")
    op.drop_table("user_sessions")
    op.drop_table("users")
