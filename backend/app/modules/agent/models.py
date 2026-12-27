"""Background job table. The worker does not claim or run jobs in Sprint 0."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.sql.elements import conv
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.checks import (
    JOB_ATTEMPT_CHECK,
    JOB_RUNNING_LEASE_CHECK,
    JOB_STATUS_CHECK,
    JOB_TARGET_TYPE_CHECK,
    JOB_TASK_TARGET_CHECK,
    JOB_TASK_TYPE_CHECK,
    JOB_TERMINAL_FINISHED_CHECK,
)


class AgentJob(Base):
    __tablename__ = "agent_jobs"
    __table_args__ = (
        CheckConstraint(JOB_TASK_TYPE_CHECK, name=conv("ck_agent_jobs_task_type")),
        CheckConstraint(JOB_TARGET_TYPE_CHECK, name=conv("ck_agent_jobs_target_type")),
        CheckConstraint(JOB_STATUS_CHECK, name=conv("ck_agent_jobs_status")),
        CheckConstraint(JOB_TASK_TARGET_CHECK, name=conv("ck_agent_jobs_task_target")),
        CheckConstraint(JOB_ATTEMPT_CHECK, name=conv("ck_agent_jobs_attempts")),
        CheckConstraint(JOB_RUNNING_LEASE_CHECK, name=conv("ck_agent_jobs_running_lease")),
        CheckConstraint(JOB_TERMINAL_FINISHED_CHECK, name=conv("ck_agent_jobs_terminal_finished")),
        CheckConstraint(
            "(authorized_at IS NULL AND authorized_by IS NULL "
            "AND authorization_fingerprint IS NULL AND authorization_generation IS NULL) "
            "OR (authorized_at IS NOT NULL AND authorized_by IS NOT NULL "
            "AND authorization_fingerprint IS NOT NULL AND authorization_generation IS NOT NULL)",
            name=conv("ck_agent_jobs_authorization_fields"),
        ),
        UniqueConstraint("user_id", "enqueue_key", name="uq_agent_jobs_user_id_enqueue_key"),
        Index("ix_agent_jobs_user_id_created_at", "user_id", text("created_at DESC")),
        Index("ix_agent_jobs_target", "target_type", "target_id"),
        Index(
            "ux_agent_jobs_contract_target",
            "target_type",
            "target_id",
            unique=True,
            postgresql_where=text("task_type = 'extract_contract_items'"),
        ),
        Index(
            "ux_agent_jobs_extract_target_active",
            "target_type",
            "target_id",
            unique=True,
            postgresql_where=text(
                "task_type = 'extract_material' "
                "AND status IN ('queued','running')"
            ),
        ),
        Index(
            "ix_agent_jobs_queued",
            "status",
            "next_attempt_at",
            postgresql_where=text("status = 'queued'"),
        ),
        Index(
            "ix_agent_jobs_running",
            "status",
            "lease_expires_at",
            postgresql_where=text("status = 'running'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_agent_jobs_user_id_users", ondelete="RESTRICT"),
        nullable=False,
    )
    plan_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("rental_plans.id", name="fk_agent_jobs_plan_id_rental_plans", ondelete="SET NULL"),
        nullable=True,
    )
    task_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_type: Mapped[str] = mapped_column(String(24), nullable=False)
    target_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'queued'"))
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("3"))
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    worker_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    result_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    authorized_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    authorized_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_agent_jobs_authorized_by_users", ondelete="SET NULL"),
        nullable=True,
    )
    authorization_fingerprint: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    authorization_generation: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    enqueue_key: Mapped[str] = mapped_column(String(200), nullable=False)
    prompt_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    model: Mapped[str | None] = mapped_column(String(80), nullable=True)
    tokens_in: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tokens_out: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class AiInstallation(Base):
    """One local AI configuration installation bound to one normal user."""

    __tablename__ = "ai_installations"
    __table_args__ = (
        Index("ix_ai_installations_user_id", "user_id"),
    )

    installation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_ai_installations_user_id_users", ondelete="RESTRICT"),
        nullable=False,
    )
    installation_secret_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    bound_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class AiBindingCode(Base):
    """Short-lived single-use code used by an authenticated user to bind a local install."""

    __tablename__ = "ai_binding_codes"
    __table_args__ = (
        UniqueConstraint("code_hash", name="uq_ai_binding_codes_code_hash"),
        Index("ix_ai_binding_codes_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_ai_binding_codes_user_id_users", ondelete="CASCADE"),
        nullable=False,
    )
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
