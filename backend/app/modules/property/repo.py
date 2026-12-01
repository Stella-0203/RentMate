"""M03 data access. Callers own the transaction.

Ownership is enforced through rental_plans.user_id; derived counts query the
tables that actually own the data (material_links / information_items).
"""

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.archive.item_models import InformationItem
from app.modules.archive.models import MaterialLink
from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property

# Re-export so service.py can use a single sentinel across both modules.
from app.modules.planning.repo import UNSET


def list_properties(
    db: Session, plan_id: uuid.UUID, page: int, size: int
) -> tuple[list[Property], int]:
    base = (
        select(Property)
        .where(Property.plan_id == plan_id)
        .order_by(Property.created_at.desc(), Property.id)
    )
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = list(db.scalars(base.offset((page - 1) * size).limit(size)))
    return rows, total


def get_property(
    db: Session, property_id: uuid.UUID, user_id: uuid.UUID
) -> Property | None:
    """Load a property only when its plan belongs to ``user_id``."""
    return db.scalar(
        select(Property)
        .join(RentalPlan, RentalPlan.id == Property.plan_id)
        .where(Property.id == property_id, RentalPlan.user_id == user_id)
    )


def create_property(
    db: Session,
    plan_id: uuid.UUID,
    *,
    name: str,
    source_channel: str | None,
    source_link: str | None,
    note: str | None,
) -> Property:
    row = Property(
        plan_id=plan_id,
        name=name,
        source_channel=source_channel,
        source_link=source_link,
        note=note,
        status="to_learn",
    )
    db.add(row)
    db.flush()
    return row


def update_property(
    db: Session, row: Property, **changes: object
) -> Property:
    """Apply only fields explicitly provided (UNSET = absent)."""
    from app.modules.planning.repo import UNSET

    for column, value in changes.items():
        if value is not UNSET:
            setattr(row, column, value)
    db.flush()
    return row


def count_materials(db: Session, property_id: uuid.UUID) -> int:
    """Active material references for this property (tombstones excluded)."""
    return db.scalar(
        select(func.count())
        .select_from(MaterialLink)
        .where(
            MaterialLink.target_type == "property",
            MaterialLink.target_id == property_id,
            MaterialLink.unlinked_at.is_(None),
        )
    ) or 0


def count_pending_items(db: Session, property_id: uuid.UUID) -> int:
    """Information items still awaiting confirmation."""
    return db.scalar(
        select(func.count())
        .select_from(InformationItem)
        .where(
            InformationItem.property_id == property_id,
            InformationItem.confirm_status == "pending",
        )
    ) or 0


def count_open_issues(db: Session, property_id: uuid.UUID) -> int:
    """Unresolved issues on this property.

    "未处理" is defined by M09 spec §9 as ``status == 'tracking'`` only;
    M03's overview and M10's comparison must read the same definition.
    The issues table arrives with migration 0007, so this is queried
    directly instead of being a placeholder.
    """
    from app.modules.issue.models import Issue

    return db.scalar(
        select(func.count())
        .select_from(Issue)
        .where(
            Issue.property_id == property_id,
            Issue.status == "tracking",
        )
    ) or 0


def pending_count(db: Session, property_id: uuid.UUID) -> int:
    """Alias kept for readability at call sites."""
    return count_pending_items(db, property_id)
