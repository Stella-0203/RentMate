"""Viewing records and append-only observations. No viewing use cases."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql.elements import conv

from app.db.base import Base

CHECKLIST_ARRAY_CHECK = "jsonb_typeof(checklist) = 'array'"


class ViewingRecord(Base):
    __tablename__ = "viewing_records"
    __table_args__ = (
        CheckConstraint(CHECKLIST_ARRAY_CHECK, name=conv("ck_viewing_records_checklist")),
        Index(
            "ix_viewing_records_property_id_viewed_at",
            "property_id",
            text("viewed_at DESC"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    property_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("properties.id", name="fk_viewing_records_property_id_properties", ondelete="RESTRICT"),
        nullable=False,
    )
    viewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    remark: Mapped[str | None] = mapped_column(Text, nullable=True)
    checklist: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    checklist_generated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

    observations: Mapped[list["ViewingObservation"]] = relationship(
        back_populates="viewing_record",
        passive_deletes=True,
    )


class ViewingObservation(Base):
    """Append-only observation text. Callers insert rows and do not update or delete them."""

    __tablename__ = "viewing_observations"
    __table_args__ = (
        Index(
            "ix_viewing_observations_viewing_record_id_observed_at",
            "viewing_record_id",
            "observed_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    viewing_record_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "viewing_records.id",
            name="fk_viewing_observations_viewing_record_id_viewing_records",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

    viewing_record: Mapped[ViewingRecord] = relationship(back_populates="observations")
