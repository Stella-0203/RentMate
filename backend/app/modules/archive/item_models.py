"""Information items, source assertions, history, and difference records.

Communication versions and viewing observations have real carrier foreign
keys. Extracted claims also have a deferred origin_claim_id reference. The
claim table itself is owned by the extraction module.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    Numeric,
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
    ASSERTION_CARRIER_CHECK,
    ASSERTION_CONTENT_CHECK,
    ASSERTION_EXCERPT_CHECK,
    ASSERTION_REVISION_CHECK,
    ASSERTION_SOURCE_STATUS_CHECK,
    ASSERTION_SOURCE_TYPE_CHECK,
    DIFFERENCE_OPEN_CHECK,
    DIFFERENCE_RESOLUTION_CHECK,
    DIFFERENCE_ROLE_CHECK,
    DIFFERENCE_STATUS_CHECK,
    HISTORY_ACTOR_CHECK,
    HISTORY_EVENT_CHECK,
    ITEM_BASELINE_VALUE_CHECK,
    ITEM_CONFIRMED_BASELINE_CHECK,
    ITEM_CONFIRM_STATUS_CHECK,
    ITEM_EXCLUDED_PRIOR_CHECK,
    ITEM_EXCLUSION_STATUS_CHECK,
    ITEM_GROUP_CHECK,
    ITEM_PENDING_BASELINE_CHECK,
    ITEM_VALUE_CHECK,
)
from app.modules.agent import models as _agent_models
from app.modules.communication import models as _communication_models
from app.modules.extraction import models as _extraction_models
from app.modules.identity import models as _identity_models
from app.modules.property import models as _property_models
from app.modules.viewing import models as _viewing_models

_ = (
    _agent_models,
    _communication_models,
    _extraction_models,
    _identity_models,
    _property_models,
    _viewing_models,
)


class InformationItem(Base):
    __tablename__ = "information_items"
    __table_args__ = (
        CheckConstraint(ITEM_CONFIRM_STATUS_CHECK, name=conv("ck_information_items_confirm_status")),
        CheckConstraint(ITEM_EXCLUSION_STATUS_CHECK, name=conv("ck_information_items_exclusion_status")),
        CheckConstraint(ITEM_PENDING_BASELINE_CHECK, name=conv("ck_information_items_pending_baseline")),
        CheckConstraint(ITEM_CONFIRMED_BASELINE_CHECK, name=conv("ck_information_items_confirmed_baseline")),
        CheckConstraint(ITEM_EXCLUDED_PRIOR_CHECK, name=conv("ck_information_items_excluded_prior")),
        CheckConstraint(ITEM_GROUP_CHECK, name=conv("ck_information_items_group")),
        CheckConstraint(ITEM_VALUE_CHECK, name=conv("ck_information_items_value")),
        CheckConstraint(ITEM_BASELINE_VALUE_CHECK, name=conv("ck_information_items_baseline_value")),
        Index("ix_information_items_property_id_confirm_status", "property_id", "confirm_status"),
        Index("ix_information_items_property_id_category", "property_id", "category"),
        Index("ix_information_items_property_id_group_id", "property_id", "group_id"),
        Index("ix_information_items_property_id_item_code", "property_id", "item_code"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    property_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("properties.id", name="fk_information_items_property_id_properties", ondelete="RESTRICT"),
        nullable=False,
    )
    item_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    nature: Mapped[str] = mapped_column(String(32), nullable=False)
    unit: Mapped[str | None] = mapped_column(String(16), nullable=True)
    condition_label: Mapped[str | None] = mapped_column(String(200), nullable=True)
    group_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    value_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    value_num: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    value_bool: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    baseline_value_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    baseline_value_num: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    baseline_value_bool: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    baseline_assertion_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    confirm_status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'pending'")
    )
    status_before_exclusion: Mapped[str | None] = mapped_column(String(16), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    excluded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class SourceAssertion(Base):
    __tablename__ = "source_assertions"
    __table_args__ = (
        CheckConstraint(ASSERTION_SOURCE_TYPE_CHECK, name=conv("ck_source_assertions_source_type")),
        CheckConstraint(ASSERTION_SOURCE_STATUS_CHECK, name=conv("ck_source_assertions_source_status")),
        CheckConstraint(ASSERTION_CARRIER_CHECK, name=conv("ck_source_assertions_carrier")),
        CheckConstraint(ASSERTION_EXCERPT_CHECK, name=conv("ck_source_assertions_excerpt")),
        CheckConstraint(ASSERTION_CONTENT_CHECK, name=conv("ck_source_assertions_content")),
        CheckConstraint(ASSERTION_REVISION_CHECK, name=conv("ck_source_assertions_revision")),
        UniqueConstraint("id", "item_id", name="uq_source_assertions_id_item_id"),
        UniqueConstraint("dedupe_key", name="uq_source_assertions_dedupe_key"),
        Index(
            "ux_source_assertions_origin_claim_id",
            "origin_claim_id",
            unique=True,
            postgresql_where=text("origin_claim_id IS NOT NULL"),
        ),
        Index("ix_source_assertions_item_id_source_status", "item_id", "source_status"),
        Index("ix_source_assertions_material_id", "material_id"),
        Index("ix_source_assertions_communication_version_id", "communication_version_id"),
        Index("ix_source_assertions_viewing_observation_id", "viewing_observation_id"),
        Index("ix_source_assertions_agent_job_id", "agent_job_id"),
        Index("ix_source_assertions_superseded_by", "superseded_by"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "information_items.id",
            name="fk_source_assertions_item_id_information_items",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    source_type: Mapped[str] = mapped_column(String(24), nullable=False)
    material_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("materials.id", name="fk_source_assertions_material_id_materials", ondelete="RESTRICT"),
        nullable=True,
    )
    communication_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "communication_versions.id",
            name="fk_source_assertions_comm_version_id",
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    viewing_observation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "viewing_observations.id",
            name="fk_source_assertions_viewing_obs_id",
            ondelete="RESTRICT",
            use_alter=True,
        ),
        nullable=True,
    )
    excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    locator: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    content_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_num: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    content_bool: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    unit: Mapped[str | None] = mapped_column(String(16), nullable=True)
    condition_label: Mapped[str | None] = mapped_column(String(200), nullable=True)
    source_status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'available'")
    )
    asserted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    asserted_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_source_assertions_asserted_by_users", ondelete="RESTRICT"),
        nullable=False,
    )
    agent_job_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("agent_jobs.id", name="fk_source_assertions_agent_job_id_agent_jobs", ondelete="SET NULL"),
        nullable=True,
    )
    origin_claim_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "extracted_claims.id",
            name="fk_source_assertions_origin_claim_id",
            deferrable=True,
            initially="DEFERRED",
            use_alter=True,
        ),
        nullable=True,
    )
    revision_of: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "source_assertions.id",
            name="fk_source_assertions_revision_of_source_assertions",
            ondelete="RESTRICT",
            use_alter=True,
        ),
        nullable=True,
    )
    superseded_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "source_assertions.id",
            name="fk_source_assertions_superseded_by_source_assertions",
            ondelete="RESTRICT",
            use_alter=True,
        ),
        nullable=True,
    )
    dedupe_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


InformationItem.__table__.append_constraint(
    ForeignKeyConstraint(
        ["baseline_assertion_id", "id"],
        ["source_assertions.id", "source_assertions.item_id"],
        name="fk_information_items_baseline_assertion",
        deferrable=True,
        initially="DEFERRED",
        use_alter=True,
    )
)


class DifferenceRecord(Base):
    __tablename__ = "difference_records"
    __table_args__ = (
        CheckConstraint(DIFFERENCE_STATUS_CHECK, name=conv("ck_difference_records_status")),
        CheckConstraint(DIFFERENCE_RESOLUTION_CHECK, name=conv("ck_difference_records_resolution_type")),
        CheckConstraint(DIFFERENCE_OPEN_CHECK, name=conv("ck_difference_records_open")),
        UniqueConstraint("id", "item_id", name="uq_difference_records_id_item_id"),
        Index(
            "ux_difference_records_open_item",
            "item_id",
            unique=True,
            postgresql_where=text("status = 'open'"),
        ),
        Index("ix_difference_records_item_id_status", "item_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "information_items.id",
            name="fk_difference_records_item_id_information_items",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'open'"))
    opened_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_difference_records_resolved_by_users", ondelete="SET NULL"),
        nullable=True,
    )
    resolution_type: Mapped[str | None] = mapped_column(String(24), nullable=True)
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    originating_job_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "agent_jobs.id",
            name="fk_difference_records_originating_job_id_agent_jobs",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class InformationHistory(Base):
    __tablename__ = "information_history"
    __table_args__ = (
        CheckConstraint(HISTORY_EVENT_CHECK, name=conv("ck_information_history_event_type")),
        CheckConstraint(HISTORY_ACTOR_CHECK, name=conv("ck_information_history_actor_type")),
        Index("ix_information_history_item_id_created_at", "item_id", text("created_at DESC")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "information_items.id",
            name="fk_information_history_item_id_information_items",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_information_history_actor_user_id_users", ondelete="SET NULL"),
        nullable=True,
    )
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    before_value: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    after_value: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    before_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    after_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    related_assertion_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "source_assertions.id",
            name="fk_information_history_related_assertion_id_source_assertions",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    related_difference_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "difference_records.id",
            name="fk_information_history_related_difference_id_difference_records",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class DifferenceRecordAssertion(Base):
    __tablename__ = "difference_record_assertions"
    __table_args__ = (
        CheckConstraint(DIFFERENCE_ROLE_CHECK, name=conv("ck_difference_record_assertions_role")),
        UniqueConstraint(
            "difference_id",
            "assertion_id",
            name="uq_difference_record_assertions_difference_id_assertion_id",
        ),
        ForeignKeyConstraint(
            ["difference_id", "item_id"],
            ["difference_records.id", "difference_records.item_id"],
            name="fk_difference_record_assertions_difference_item",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["assertion_id", "item_id"],
            ["source_assertions.id", "source_assertions.item_id"],
            name="fk_difference_record_assertions_assertion_item",
        ),
        Index("ix_difference_record_assertions_assertion_id", "assertion_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    difference_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    assertion_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
