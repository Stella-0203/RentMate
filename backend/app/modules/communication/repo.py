"""M06 data access. Callers own the transaction.

Records are never deleted (phase-4 §3.6.1); versions are INSERT/SELECT only.
Ownership is enforced through properties -> rental_plans.user_id. Attachments
are active ``material_links`` with target_type='communication'.
"""

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.archive.models import Material, MaterialLink
from app.modules.communication.models import CommunicationRecord, CommunicationVersion
from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property

# Attachments target the record, not a version (ENUM §4 + design checklist §2.4).
ATTACHMENT_TARGET_TYPE = "communication"


def get_owned_plan(db: Session, plan_id: uuid.UUID, user_id: uuid.UUID) -> RentalPlan | None:
    return db.scalar(
        select(RentalPlan).where(RentalPlan.id == plan_id, RentalPlan.user_id == user_id)
    )


def get_owned_property(db: Session, property_id: uuid.UUID, user_id: uuid.UUID) -> Property | None:
    return db.scalar(
        select(Property)
        .join(RentalPlan, RentalPlan.id == Property.plan_id)
        .where(Property.id == property_id, RentalPlan.user_id == user_id)
    )


def list_records(
    db: Session, property_id: uuid.UUID, page: int, size: int
) -> tuple[list[CommunicationRecord], int]:
    base = (
        select(CommunicationRecord)
        .where(CommunicationRecord.property_id == property_id)
        .order_by(CommunicationRecord.occurred_at.desc(), CommunicationRecord.id)
    )
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = list(db.scalars(base.offset((page - 1) * size).limit(size)))
    return rows, total


def get_owned_record(
    db: Session, record_id: uuid.UUID, user_id: uuid.UUID
) -> CommunicationRecord | None:
    return db.scalar(
        select(CommunicationRecord)
        .join(Property, Property.id == CommunicationRecord.property_id)
        .join(RentalPlan, RentalPlan.id == Property.plan_id)
        .where(CommunicationRecord.id == record_id, RentalPlan.user_id == user_id)
    )


def get_owned_record_for_update(
    db: Session, record_id: uuid.UUID, user_id: uuid.UUID
) -> CommunicationRecord | None:
    """Lock an owned record for a disposition/current-round check."""
    return db.scalar(
        select(CommunicationRecord)
        .join(Property, Property.id == CommunicationRecord.property_id)
        .join(RentalPlan, RentalPlan.id == Property.plan_id)
        .where(CommunicationRecord.id == record_id, RentalPlan.user_id == user_id)
        .with_for_update(of=CommunicationRecord)
        .execution_options(populate_existing=True)
    )


def get_owned_version(
    db: Session,
    version_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    record_id: uuid.UUID | None = None,
) -> tuple[CommunicationVersion, CommunicationRecord] | None:
    """Read one version through record -> property -> plan -> user ownership.

    The optional record_id is a caller-side consistency guard; a mismatch is
    treated exactly like a missing/foreign version.
    """

    statement = (
        select(CommunicationVersion, CommunicationRecord)
        .join(CommunicationRecord, CommunicationRecord.id == CommunicationVersion.record_id)
        .join(Property, Property.id == CommunicationRecord.property_id)
        .join(RentalPlan, RentalPlan.id == Property.plan_id)
        .where(
            CommunicationVersion.id == version_id,
            RentalPlan.user_id == user_id,
        )
    )
    if record_id is not None:
        statement = statement.where(CommunicationRecord.id == record_id)
    row = db.execute(statement).first()
    if row is None:
        return None
    return row[0], row[1]


def get_record_for_update(
    db: Session, record_id: uuid.UUID
) -> CommunicationRecord | None:
    """Lock the record row so version_no assignment is serialized."""
    return db.scalar(
        select(CommunicationRecord)
        .where(CommunicationRecord.id == record_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def insert_record(
    db: Session,
    property_id: uuid.UUID,
    *,
    occurred_at: datetime,
    counterparty: str | None,
    channel: str | None,
) -> CommunicationRecord:
    row = CommunicationRecord(
        property_id=property_id,
        occurred_at=occurred_at,
        counterparty=counterparty,
        channel=channel,
        current_version_no=1,
    )
    db.add(row)
    db.flush()
    return row


def insert_version(
    db: Session,
    record_id: uuid.UUID,
    *,
    version_no: int,
    content: str,
    change_type: str,
    created_by: uuid.UUID,
    change_summary: str | None = None,
) -> CommunicationVersion:
    """INSERT a version row. There is deliberately no UPDATE/DELETE helper."""
    row = CommunicationVersion(
        record_id=record_id,
        version_no=version_no,
        content=content,
        change_type=change_type,
        change_summary=change_summary,
        created_by=created_by,
    )
    db.add(row)
    db.flush()
    return row


def list_versions(db: Session, record_id: uuid.UUID) -> list[CommunicationVersion]:
    return list(
        db.scalars(
            select(CommunicationVersion)
            .where(CommunicationVersion.record_id == record_id)
            .order_by(CommunicationVersion.version_no.asc())
        )
    )


def current_version(
    db: Session, record_id: uuid.UUID
) -> CommunicationVersion | None:
    return db.scalar(
        select(CommunicationVersion)
        .where(CommunicationVersion.record_id == record_id)
        .order_by(CommunicationVersion.version_no.desc())
        .limit(1)
    )


def list_attachments(db: Session, record_id: uuid.UUID) -> list[Material]:
    """Active material links for a communication record (tombstones excluded)."""
    return list(
        db.scalars(
            select(Material)
            .join(
                MaterialLink,
                (MaterialLink.material_id == Material.id)
                & (MaterialLink.target_type == ATTACHMENT_TARGET_TYPE)
                & (MaterialLink.target_id == record_id)
                & (MaterialLink.unlinked_at.is_(None)),
            )
            .where(Material.deleted_at.is_(None))
            .order_by(Material.created_at.asc(), Material.id)
        )
    )


def active_attachment_ids(db: Session, record_id: uuid.UUID) -> set[uuid.UUID]:
    return set(
        db.scalars(
            select(MaterialLink.material_id).where(
                MaterialLink.target_type == ATTACHMENT_TARGET_TYPE,
                MaterialLink.target_id == record_id,
                MaterialLink.unlinked_at.is_(None),
            )
        )
    )
