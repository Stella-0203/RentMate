"""Extracted claims from communication versions and viewing observations.

This module defines persistence metadata only. Claim use cases, disposition,
alignment, and eligibility logic arrive in later batches. The three target_*
columns are nullable alignment hints; they do not mean an item is associated
or confirmed.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CHAR,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.elements import conv

from app.db.base import Base
from app.db.checks import (
    CLAIM_CARRIER_CHECK,
    CLAIM_CONFIDENCE_CHECK,
    CLAIM_DISPOSED_CHECK,
    CLAIM_DISPOSITION_CHECK,
    CLAIM_DISPOSITION_REFERENCE_CHECK,
    CLAIM_SOURCE_TYPE_CHECK,
    CLAIM_TYPE_CHECK,
)


class ExtractedClaim(Base):
    __tablename__ = "extracted_claims"
    __table_args__ = (
        CheckConstraint(CLAIM_SOURCE_TYPE_CHECK, name=conv("ck_extracted_claims_source_type")),
        CheckConstraint(CLAIM_CARRIER_CHECK, name=conv("ck_extracted_claims_carrier")),
        CheckConstraint(CLAIM_TYPE_CHECK, name=conv("ck_extracted_claims_claim_type")),
        CheckConstraint(CLAIM_DISPOSITION_CHECK, name=conv("ck_extracted_claims_disposition")),
        CheckConstraint(
            CLAIM_DISPOSITION_REFERENCE_CHECK,
            name=conv("ck_extracted_claims_disposition_refs"),
        ),
        CheckConstraint(CLAIM_DISPOSED_CHECK, name=conv("ck_extracted_claims_disposed")),
        CheckConstraint(CLAIM_CONFIDENCE_CHECK, name=conv("ck_extracted_claims_confidence")),
        Index("ix_extracted_claims_property_id_disposition", "property_id", "disposition"),
        Index("ix_extracted_claims_property_id_created_at", "property_id", text("created_at DESC")),
        Index("ix_extracted_claims_agent_job_id", "agent_job_id"),
        Index("ix_extracted_claims_comm_version_job", "communication_version_id", "agent_job_id"),
        Index("ix_extracted_claims_view_obs_job", "viewing_observation_id", "agent_job_id"),
        Index("ix_extracted_claims_property_target_code", "property_id", "target_item_code"),
        Index(
            "ux_extracted_claims_comm_job_hash",
            "agent_job_id",
            "content_hash",
            unique=True,
            postgresql_where=text("communication_version_id IS NOT NULL"),
        ),
        Index(
            "ux_extracted_claims_view_job_hash",
            "agent_job_id",
            "content_hash",
            unique=True,
            postgresql_where=text("viewing_observation_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    property_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "properties.id",
            name="fk_extracted_claims_property_id_properties",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    source_type: Mapped[str] = mapped_column(String(24), nullable=False)
    communication_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "communication_versions.id",
            name="fk_extracted_claims_comm_version_id",
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    viewing_observation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "viewing_observations.id",
            name="fk_extracted_claims_view_obs_id",
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    claim_type: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    original_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    excerpt: Mapped[str] = mapped_column(Text, nullable=False)
    locator: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3), nullable=True)
    uncertainty_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_item_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_item_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    condition_label: Mapped[str | None] = mapped_column(String(200), nullable=True)
    disposition: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'pending'")
    )
    resulting_item_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "information_items.id",
            name="fk_extracted_claims_result_item_id",
            deferrable=True,
            initially="DEFERRED",
        ),
        nullable=True,
    )
    resulting_assertion_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "source_assertions.id",
            name="fk_extracted_claims_result_assertion_id",
            deferrable=True,
            initially="DEFERRED",
            use_alter=True,
        ),
        nullable=True,
    )
    resulting_issue_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "issues.id",
            name="fk_extracted_claims_result_issue_id",
            deferrable=True,
            initially="DEFERRED",
        ),
        nullable=True,
    )
    disposed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "users.id",
            name="fk_extracted_claims_disposed_by_users",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    disposed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    agent_job_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "agent_jobs.id",
            name="fk_extracted_claims_agent_job_id_agent_jobs",
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    content_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    dedupe_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
