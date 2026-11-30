"""Planning tables: rental_plans and requirements.

RentalPlan is the Sprint 0 table. Requirement is metadata only; no use cases.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    SmallInteger,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.elements import conv

from app.db.base import Base
from app.db.checks import (
    REQUIREMENT_CONSTRAINT_TYPE_CHECK,
    REQUIREMENT_DELETED_CHECK,
    REQUIREMENT_IMPORTANCE_CHECK,
    REQUIREMENT_STATUS_CHECK,
)


class RentalPlan(Base):
    __tablename__ = "rental_plans"
    __table_args__ = (
        Index("ix_rental_plans_user_id_created_at", "user_id", text("created_at DESC")),
        Index(
            "ix_rental_plans_user_id_demo",
            "user_id",
            postgresql_where=text("is_demo = true"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_rental_plans_user_id_users", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    target_city: Mapped[str | None] = mapped_column(String(80), nullable=True)
    target_area: Mapped[str | None] = mapped_column(String(120), nullable=True)
    expected_start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    expected_end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class Requirement(Base):
    __tablename__ = "requirements"
    __table_args__ = (
        CheckConstraint(REQUIREMENT_CONSTRAINT_TYPE_CHECK, name=conv("ck_requirements_constraint_type")),
        CheckConstraint(REQUIREMENT_IMPORTANCE_CHECK, name=conv("ck_requirements_importance")),
        CheckConstraint(REQUIREMENT_STATUS_CHECK, name=conv("ck_requirements_status")),
        CheckConstraint(REQUIREMENT_DELETED_CHECK, name=conv("ck_requirements_deleted")),
        Index("ix_requirements_plan_id_status", "plan_id", "status"),
        Index("ix_requirements_plan_id_dimension", "plan_id", "dimension"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    plan_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("rental_plans.id", name="fk_requirements_plan_id_rental_plans", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    dimension: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    constraint_type: Mapped[str] = mapped_column(String(16), nullable=False)
    importance: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'active'"))
    item_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    operator: Mapped[str | None] = mapped_column(String(8), nullable=True)
    value_num: Mapped[float | None] = mapped_column(Numeric(14, 4), nullable=True)
    value_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    unit: Mapped[str | None] = mapped_column(String(16), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
