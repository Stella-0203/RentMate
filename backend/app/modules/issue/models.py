"""M09 issue tables: issues, issue_links, issue_logs.

Field definitions follow the M06/M09 migration design checklist §3.1-§3.3.
``priority`` is intentionally absent (not in the API contract). The append-only
guard on issue_logs is installed by migration 0007, not by an ORM event.

The CHECK strings are intentionally local: the developer branch may not have
the migration owner's new app.db.checks constants yet, so this module must
remain importable on its own. The strings match 0007_issues exactly.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

ISSUE_STATUS_CHECK = "status IN ('tracking', 'resolved', 'closed_unresolved')"
ISSUE_ORIGIN_CHECK = "origin IN ('manual', 'viewing', 'verification', 'claim')"
ISSUE_LINK_TARGET_TYPE_CHECK = (
    "target_type IN ('information_item', 'material', 'viewing_record',"
    " 'extracted_claim', 'verification_item')"
)
ISSUE_RESOLVED_AT_CHECK = "((status = 'resolved') = (resolved_at IS NOT NULL))"
ISSUE_CLOSED_AT_CHECK = "((status = 'closed_unresolved') = (closed_at IS NOT NULL))"


class Issue(Base):
    __tablename__ = "issues"
    __table_args__ = (
        CheckConstraint(ISSUE_STATUS_CHECK, name="ck_issues_status"),
        CheckConstraint(ISSUE_ORIGIN_CHECK, name="ck_issues_origin"),
        CheckConstraint(ISSUE_RESOLVED_AT_CHECK, name="ck_issues_resolved_at"),
        CheckConstraint(ISSUE_CLOSED_AT_CHECK, name="ck_issues_closed_at"),
        Index("ix_issues_property_id_status", "property_id", "status"),
        Index("ix_issues_property_id_created_at", "property_id", text("created_at DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    property_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("properties.id", name="fk_issues_property_id_properties", ondelete="RESTRICT"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, server_default=text("'tracking'")
    )
    # No DB default: origin is server-managed by the application ('manual' for
    # user-created issues; M05/M07/M08 pass their own origin).
    origin: Mapped[str] = mapped_column(String(24), nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_issues_created_by_users", ondelete="RESTRICT"),
        nullable=False,
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class IssueLink(Base):
    """Polymorphic link. Target existence/ownership is checked in the app layer."""

    __tablename__ = "issue_links"
    __table_args__ = (
        CheckConstraint(ISSUE_LINK_TARGET_TYPE_CHECK, name="ck_issue_links_target_type"),
        UniqueConstraint(
            "issue_id",
            "target_type",
            "target_id",
            name="uq_issue_links_issue_id_target_type_target_id",
        ),
        Index("ix_issue_links_target_type_target_id", "target_type", "target_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    issue_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("issues.id", name="fk_issue_links_issue_id_issues", ondelete="CASCADE"),
        nullable=False,
    )
    target_type: Mapped[str] = mapped_column(String(24), nullable=False)
    target_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    linked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class IssueLog(Base):
    """Append-only log. No UPDATE/DELETE helper is exposed in repo/service."""

    __tablename__ = "issue_logs"
    __table_args__ = (
        Index("ix_issue_logs_issue_id_created_at", "issue_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    issue_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("issues.id", name="fk_issue_logs_issue_id_issues", ondelete="CASCADE"),
        nullable=False,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_issue_logs_actor_user_id_users", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
