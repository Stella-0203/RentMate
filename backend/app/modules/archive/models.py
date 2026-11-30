"""Material and material-link tables. Metadata only; no archive use cases."""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CHAR,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.elements import conv

from app.db.base import Base
from app.db.checks import (
    MATERIAL_ACTIVE_CONTENT_CHECK,
    MATERIAL_LINK_TARGET_TYPE_CHECK,
    MATERIAL_ORIGIN_CHECK,
    MATERIAL_PARSE_STATUS_CHECK,
    MATERIAL_TOMBSTONE_CONTENT_CHECK,
    MATERIAL_TYPE_CHECK,
)


class Material(Base):
    __tablename__ = "materials"
    __table_args__ = (
        CheckConstraint(MATERIAL_TYPE_CHECK, name=conv("ck_materials_material_type")),
        CheckConstraint(MATERIAL_ORIGIN_CHECK, name=conv("ck_materials_origin")),
        CheckConstraint(MATERIAL_PARSE_STATUS_CHECK, name=conv("ck_materials_parse_status")),
        CheckConstraint(MATERIAL_ACTIVE_CONTENT_CHECK, name=conv("ck_materials_active_content")),
        CheckConstraint(MATERIAL_TOMBSTONE_CONTENT_CHECK, name=conv("ck_materials_tombstone_content")),
        Index("ix_materials_plan_id_created_at", "plan_id", text("created_at DESC")),
        Index("ix_materials_plan_id_parse_status", "plan_id", "parse_status"),
        Index("ix_materials_checksum_sha256", "checksum_sha256"),
        Index(
            "ux_materials_storage_key",
            "storage_key",
            unique=True,
            postgresql_where=text("storage_key IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    plan_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("rental_plans.id", name="fk_materials_plan_id_rental_plans", ondelete="RESTRICT"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    material_type: Mapped[str] = mapped_column(String(16), nullable=False)
    origin: Mapped[str] = mapped_column(String(24), nullable=False)
    content_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    parsed_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    storage_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    mime_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    byte_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    checksum_sha256: Mapped[str | None] = mapped_column(CHAR(64), nullable=True)
    parse_status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=text("'pending'")
    )
    parse_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    uploaded_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_materials_uploaded_by_users", ondelete="RESTRICT"),
        nullable=False,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    content_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class MaterialLink(Base):
    __tablename__ = "material_links"
    __table_args__ = (
        CheckConstraint(MATERIAL_LINK_TARGET_TYPE_CHECK, name=conv("ck_material_links_target_type")),
        Index(
            "ux_material_links_active_target",
            "material_id",
            "target_type",
            "target_id",
            unique=True,
            postgresql_where=text("unlinked_at IS NULL"),
        ),
        Index("ix_material_links_target", "target_type", "target_id", "unlinked_at"),
        Index("ix_material_links_material_id_unlinked_at", "material_id", "unlinked_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    material_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("materials.id", name="fk_material_links_material_id_materials", ondelete="RESTRICT"),
        nullable=False,
    )
    target_type: Mapped[str] = mapped_column(String(24), nullable=False)
    target_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    linked_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_material_links_linked_by_users", ondelete="RESTRICT"),
        nullable=False,
    )
    linked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    unlinked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


from app.modules.archive import item_models as item_models  # noqa: E402,F401
