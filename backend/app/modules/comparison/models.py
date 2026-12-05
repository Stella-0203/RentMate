"""Comparison plan, dimensions, immutable results and summaries."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.elements import conv

from app.db.base import Base
from app.db.checks import (
    COMPARISON_DIMENSION_SOURCE_CHECK,
    COMPARISON_IDEMPOTENCY_PAIR_CHECK,
    COMPARISON_SNAPSHOT_CHECK,
    COMPARISON_SORT_ORDER_CHECK,
)


class ComparisonPlan(Base):
    __tablename__ = "comparison_plans"
    __table_args__ = (
        Index("ix_comparison_plans_plan_id_created_at", "plan_id", text("created_at DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    plan_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "rental_plans.id",
            name="fk_comparison_plans_plan_id_rental_plans",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_comparison_plans_created_by_users", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class ComparisonPlanProperty(Base):
    __tablename__ = "comparison_plan_properties"
    __table_args__ = (Index("ix_comparison_plan_properties_property_id", "property_id"),)

    comparison_plan_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "comparison_plans.id",
            name="fk_comparison_plan_properties_plan_id_comparison_plans",
            ondelete="CASCADE",
        ),
        primary_key=True,
    )
    property_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "properties.id",
            name="fk_comparison_plan_properties_property_id_properties",
            ondelete="RESTRICT",
        ),
        primary_key=True,
    )
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class ComparisonDimension(Base):
    __tablename__ = "comparison_dimensions"
    __table_args__ = (
        CheckConstraint(COMPARISON_DIMENSION_SOURCE_CHECK, name=conv("ck_comparison_dimensions_source")),
        CheckConstraint(COMPARISON_SORT_ORDER_CHECK, name=conv("ck_comparison_dimensions_sort_order")),
        Index("ix_comparison_dimensions_plan_id_sort_order", "comparison_plan_id", "sort_order"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    comparison_plan_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "comparison_plans.id",
            name="fk_comparison_dimensions_plan_id_comparison_plans",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    item_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class ComparisonResult(Base):
    __tablename__ = "comparison_results"
    __table_args__ = (
        CheckConstraint(COMPARISON_SNAPSHOT_CHECK, name=conv("ck_comparison_results_snapshot")),
        CheckConstraint(
            COMPARISON_IDEMPOTENCY_PAIR_CHECK,
            name=conv("ck_comparison_results_idempotency_pair"),
        ),
        Index(
            "ux_comparison_results_created_by_idempotency_key",
            "created_by",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
        Index(
            "ix_comparison_results_plan_id_created_at",
            "comparison_plan_id",
            text("created_at DESC"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    comparison_plan_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "comparison_plans.id",
            name="fk_comparison_results_plan_id_comparison_plans",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_comparison_results_created_by_users", ondelete="RESTRICT"),
        nullable=False,
    )
    input_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    snapshot_version: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("1")
    )
    stale_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stale_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    request_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class ComparisonSummary(Base):
    __tablename__ = "comparison_summaries"
    __table_args__ = (
        Index("ix_comparison_summaries_result_id_created_at", "result_id", text("created_at DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    result_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "comparison_results.id",
            name="fk_comparison_summaries_result_id_comparison_results",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    agent_job_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "agent_jobs.id",
            name="fk_comparison_summaries_agent_job_id_agent_jobs",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    summary_text: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str | None] = mapped_column(String(80), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


__all__ = [
    "ComparisonDimension",
    "ComparisonPlan",
    "ComparisonPlanProperty",
    "ComparisonResult",
    "ComparisonSummary",
]
