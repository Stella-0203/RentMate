"""Per-task AI authorization, account binding and binding codes (P3.2-A).

Revision ID: 0018_ai_task_authorization
Revises: 0017_extract_job_active
Create Date: 2026-12-28

Existing queued jobs keep NULL authorization columns, which means "not
authorized to call an external model". No existing job status or business row
is modified by this migration.
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0018_ai_task_authorization"
down_revision: str | Sequence[str] | None = "0017_extract_job_active"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ai_installations",
        sa.Column("installation_id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("installation_secret_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "bound_at",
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
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_ai_installations_user_id_users",
            ondelete="RESTRICT",
        ),
    )
    op.create_index(
        "ix_ai_installations_user_id",
        "ai_installations",
        ["user_id"],
    )

    op.create_table(
        "ai_binding_codes",
        sa.Column(
            "id",
            sa.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("user_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_ai_binding_codes_user_id_users",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("code_hash", name="uq_ai_binding_codes_code_hash"),
    )
    op.create_index(
        "ix_ai_binding_codes_user_id",
        "ai_binding_codes",
        ["user_id"],
    )

    op.add_column(
        "agent_jobs",
        sa.Column("authorized_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "agent_jobs",
        sa.Column("authorized_by", sa.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "agent_jobs",
        sa.Column("authorization_fingerprint", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "agent_jobs",
        sa.Column("authorization_generation", sa.String(length=64), nullable=True),
    )
    op.create_foreign_key(
        "fk_agent_jobs_authorized_by_users",
        "agent_jobs",
        "users",
        ["authorized_by"],
        ["id"],
        ondelete="SET NULL",
    )
    op.execute(
        """
        ALTER TABLE agent_jobs
        ADD CONSTRAINT ck_agent_jobs_authorization_fields CHECK (
            (
                authorized_at IS NULL
                AND authorized_by IS NULL
                AND authorization_fingerprint IS NULL
                AND authorization_generation IS NULL
            )
            OR (
                authorized_at IS NOT NULL
                AND authorized_by IS NOT NULL
                AND authorization_fingerprint IS NOT NULL
                AND authorization_generation IS NOT NULL
            )
        )
        """
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON TABLE ai_installations, ai_binding_codes TO rentmate_app"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE agent_jobs DROP CONSTRAINT IF EXISTS ck_agent_jobs_authorization_fields"
    )
    op.drop_constraint(
        "fk_agent_jobs_authorized_by_users",
        "agent_jobs",
        type_="foreignkey",
    )
    op.drop_column("agent_jobs", "authorization_generation")
    op.drop_column("agent_jobs", "authorization_fingerprint")
    op.drop_column("agent_jobs", "authorized_by")
    op.drop_column("agent_jobs", "authorized_at")
    op.drop_table("ai_binding_codes")
    op.drop_table("ai_installations")
