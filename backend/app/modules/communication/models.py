"""M06 communication tables: records and append-only versions.

Field definitions follow the M06/M09 migration design checklist §2.1/§2.2
(phase-4 §3.6.1/§3.6.2 plus the lead's 2026-11-29 decision: a single nullable
``counterparty`` and a nullable ``channel``). This module defines ORM models
only: the migration and user-side registration stay with the migration owner.
"""

import uuid
from datetime import datetime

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
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.elements import conv

from app.db.base import Base

COMMUNICATION_CHANNELS = ("wechat", "phone", "offline", "other")
COMMUNICATION_CHANGE_TYPES = ("create", "append", "edit")

COMMUNICATION_CHANNEL_CHECK = (
    "channel IS NULL OR channel IN ('wechat', 'phone', 'offline', 'other')"
)
COMMUNICATION_CURRENT_VERSION_CHECK = "current_version_no >= 1"
COMMUNICATION_VERSION_NO_CHECK = "version_no >= 1"
COMMUNICATION_CHANGE_TYPE_CHECK = (
    "change_type IN ('create', 'append', 'edit')"
)


class CommunicationRecord(Base):
    __tablename__ = "communication_records"
    __table_args__ = (
        CheckConstraint(
            COMMUNICATION_CHANNEL_CHECK, name=conv("ck_communication_records_channel")
        ),
        CheckConstraint(
            COMMUNICATION_CURRENT_VERSION_CHECK,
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
        ForeignKey(
            "properties.id",
            name="fk_communication_records_property_id_properties",
            ondelete="RESTRICT",
        ),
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
    """Immutable version rows. Repo/service expose INSERT and SELECT only."""

    __tablename__ = "communication_versions"
    __table_args__ = (
        UniqueConstraint(
            "record_id",
            "version_no",
            name="uq_communication_versions_record_id_version_no",
        ),
        CheckConstraint(
            COMMUNICATION_VERSION_NO_CHECK, name=conv("ck_communication_versions_version_no")
        ),
        CheckConstraint(
            COMMUNICATION_CHANGE_TYPE_CHECK, name=conv("ck_communication_versions_change_type")
        ),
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
