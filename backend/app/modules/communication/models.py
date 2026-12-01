"""Communication records and immutable versions. No communication use cases."""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.elements import conv

from app.db.base import Base
from app.db.checks import (
    COMMUNICATION_CHANGE_TYPE_CHECK,
    COMMUNICATION_CHANNEL_CHECK,
    COMMUNICATION_CURRENT_VERSION_NO_CHECK,
    COMMUNICATION_VERSION_NO_CHECK,
)


class CommunicationRecord(Base):
    __tablename__ = "communication_records"
    __table_args__ = (
        CheckConstraint(COMMUNICATION_CHANNEL_CHECK, name=conv("ck_communication_records_channel")),
        CheckConstraint(
            COMMUNICATION_CURRENT_VERSION_NO_CHECK,
            name=conv("ck_communication_records_current_version_no"),
        ),
        Index(
            "ix_communication_records_property_id_occurred_at",
            "property_id",
            text("occurred_at DESC"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    property_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("properties.id", name="fk_communication_records_property_id_properties", ondelete="RESTRICT"),
        nullable=False,
    )
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    counterparty: Mapped[str | None] = mapped_column(String(120), nullable=True)
    channel: Mapped[str | None] = mapped_column(String(16), nullable=True)
    current_version_no: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("1")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class CommunicationVersion(Base):
    __tablename__ = "communication_versions"
    __table_args__ = (
        UniqueConstraint("record_id", "version_no", name="uq_communication_versions_record_id_version_no"),
        CheckConstraint(COMMUNICATION_VERSION_NO_CHECK, name=conv("ck_communication_versions_version_no")),
        CheckConstraint(COMMUNICATION_CHANGE_TYPE_CHECK, name=conv("ck_communication_versions_change_type")),
        Index(
            "ix_communication_versions_record_id_created_at",
            "record_id",
            text("created_at DESC"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    record_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "communication_records.id",
            name="fk_communication_versions_record_id_communication_records",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    change_type: Mapped[str] = mapped_column(String(16), nullable=False)
    change_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_communication_versions_created_by_users", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
