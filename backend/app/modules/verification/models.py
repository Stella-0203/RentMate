"""ORM models for M08 verification tasks and items.

Evidence snapshots are JSONB. ``archive_link_status`` is an explicit M08 link
state, separate from the archive item's confirm/source status. Task status is
derived: completed_at -> completed, closed_at -> closed, otherwise processing.
M11 owns Job execution state; closed tasks are immutable business history.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.elements import conv

from app.db.base import Base
from app.db.checks import (
    VERIFICATION_ARCHIVE_LINK_ID_CHECK,
    VERIFICATION_ARCHIVE_LINK_SNAPSHOT_CHECK,
    VERIFICATION_ARCHIVE_LINK_STATUS_CHECK,
    VERIFICATION_DISPOSED_CHECK,
    VERIFICATION_DISPOSITION_CHECK,
    VERIFICATION_FOUND_EXCERPT_CHECK,
    VERIFICATION_ITEM_CODE_CHECK,
    VERIFICATION_TASK_CLOSED_PAIR_CHECK,
    VERIFICATION_TASK_CLOSED_REASON_CHECK,
    VERIFICATION_TASK_COMPLETED_CLOSED_CHECK,
    VERIFICATION_TASK_SUPERSEDES_SELF_CHECK,
    VERIFICATION_TEXT_MATCH_CHECK,
    VERIFICATION_UNLINKED_TEXT_MATCH_CHECK,
)


class VerificationTask(Base):
    __tablename__ = "verification_tasks"
    __table_args__ = (
        CheckConstraint(
            VERIFICATION_TASK_CLOSED_PAIR_CHECK,
            name=conv("ck_verification_tasks_closed_pair"),
        ),
        CheckConstraint(
            VERIFICATION_TASK_COMPLETED_CLOSED_CHECK,
            name=conv("ck_verification_tasks_completed_closed"),
        ),
        CheckConstraint(
            VERIFICATION_TASK_CLOSED_REASON_CHECK,
            name=conv("ck_verification_tasks_closed_reason"),
        ),
        CheckConstraint(
            VERIFICATION_TASK_SUPERSEDES_SELF_CHECK,
            name=conv("ck_verification_tasks_supersedes_self"),
        ),
        UniqueConstraint(
            "supersedes_task_id",
            name="uq_verification_tasks_supersedes_task_id",
        ),
        Index("ix_verification_tasks_property_id_created_at", "property_id", text("created_at DESC")),
        Index(
            "ux_verification_tasks_unfinished_material",
            "contract_material_id",
            unique=True,
            postgresql_where=text("completed_at IS NULL AND closed_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    property_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "properties.id",
            name="fk_verification_tasks_property_id_properties",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    contract_material_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "materials.id",
            name="fk_verification_tasks_contract_material_id_materials",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "users.id",
            name="fk_verification_tasks_created_by_users",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    closed_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    supersedes_task_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "verification_tasks.id",
            name="fk_verification_tasks_supersedes_task_id_verification_tasks",
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    unlinked_claim_snapshot: Mapped[list[Any]] = mapped_column(
        JSONB(none_as_null=True), nullable=False, server_default=text("'[]'::jsonb")
    )
    unlinked_claim_snapshot_version: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("1")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class VerificationItem(Base):
    __tablename__ = "verification_items"
    __table_args__ = (
        CheckConstraint(VERIFICATION_ITEM_CODE_CHECK, name=conv("ck_verification_items_item_code")),
        CheckConstraint(
            VERIFICATION_ARCHIVE_LINK_STATUS_CHECK,
            name=conv("ck_verification_items_archive_link_status"),
        ),
        CheckConstraint(
            VERIFICATION_ARCHIVE_LINK_ID_CHECK,
            name=conv("ck_verification_items_archive_link_id"),
        ),
        CheckConstraint(
            VERIFICATION_ARCHIVE_LINK_SNAPSHOT_CHECK,
            name=conv("ck_verification_items_archive_link_snapshot"),
        ),
        CheckConstraint(
            VERIFICATION_UNLINKED_TEXT_MATCH_CHECK,
            name=conv("ck_verification_items_unlinked_text_match"),
        ),
        CheckConstraint(
            VERIFICATION_TEXT_MATCH_CHECK,
            name=conv("ck_verification_items_text_match"),
        ),
        CheckConstraint(
            VERIFICATION_DISPOSITION_CHECK,
            name=conv("ck_verification_items_disposition"),
        ),
        CheckConstraint(
            VERIFICATION_FOUND_EXCERPT_CHECK,
            name=conv("ck_verification_items_found_excerpt"),
        ),
        CheckConstraint(
            VERIFICATION_DISPOSED_CHECK,
            name=conv("ck_verification_items_disposed"),
        ),
        UniqueConstraint(
            "task_id",
            "item_code",
            name="uq_verification_items_task_id_item_code",
        ),
        Index("ix_verification_items_archive_item_id", "archive_item_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    task_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "verification_tasks.id",
            name="fk_verification_items_task_id_verification_tasks",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    item_code: Mapped[str] = mapped_column(String(32), nullable=False)
    found: Mapped[bool] = mapped_column(Boolean, nullable=False)
    excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    locator: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    archive_item_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "information_items.id",
            name="fk_verification_items_archive_item_id_information_items",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    archive_link_status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'unlinked'")
    )
    archive_value_snapshot: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    claim_snapshot: Mapped[list[Any]] = mapped_column(
        JSONB(none_as_null=True), nullable=False, server_default=text("'[]'::jsonb")
    )
    snapshot_version: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("1")
    )
    text_match: Mapped[str | None] = mapped_column(String(16), nullable=True)
    disposition: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'pending'")
    )
    manual_excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    disposition_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    disposed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "users.id",
            name="fk_verification_items_disposed_by_users",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    disposed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
