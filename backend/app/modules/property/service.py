"""Property business rules as pure functions (no database access).

M03 is a simple module with no state machine: any status may move to any
other, but only through PROP-04 and never through an automatic process
(01 doc §4.3). The contract rules that are expressible without a database:

1. creation has no status input — every property starts at to_learn;
2. abandoned/signed are excluded from NEW comparisons by default (M10
   judges at read time; historical results are never rewritten);
3. business facts (rent, deposit, ...) never live on the property row —
   they are information items in M04.

Database access and the PROP-05 aggregation wiring land together with the
properties migration (batch 0002).
"""

from app.modules.property.schemas import PropertyStatus

DEFAULT_STATUS = PropertyStatus.TO_LEARN


def enters_new_comparison(status: PropertyStatus) -> bool:
    """Whether a property joins newly generated comparisons by default.

    Contract/01 doc §4.3: abandoned/signed are excluded from new generations;
    the comparison module may still include them explicitly, and historical
    results are unaffected.
    """
    return status not in (PropertyStatus.ABANDONED, PropertyStatus.SIGNED)


# ---------------------------------------------------------------------------
# Transaction orchestration (layer 2). The pure rule above stays untouched;
# everything below composes it with repo calls and owns no SQL of its own.
# ---------------------------------------------------------------------------

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.archive import queries as archive_queries
from app.modules.planning.models import RentalPlan
from app.modules.property import repo
from app.modules.property.models import Property
from app.modules.property.schemas import PropertyCreate, PropertyStatus, PropertyUpdate
from app.shared.errors import AppError

_MISSING = "资源不存在"


def _overreach() -> AppError:
    return AppError("OVERREACH", _MISSING)


def get_owned_plan(db: Session, plan_id: uuid.UUID, user_id: uuid.UUID) -> RentalPlan:
    plan = db.scalar(
        select(RentalPlan).where(RentalPlan.id == plan_id, RentalPlan.user_id == user_id)
    )
    if plan is None:
        raise _overreach()
    return plan


def list_properties(db: Session, plan: RentalPlan, page: int, size: int):
    return repo.list_properties(db, plan.id, page, size)


def get_owned_property(
    db: Session, property_id: uuid.UUID, user_id: uuid.UUID
) -> Property:
    row = repo.get_property(db, property_id, user_id)
    if row is None:
        raise _overreach()
    return row


def create_property(db: Session, plan: RentalPlan, payload: PropertyCreate) -> Property:
    """Lightweight create: no status input; every property starts to_learn."""
    return repo.create_property(
        db,
        plan.id,
        name=payload.name,
        source_channel=payload.source_channel,
        source_link=payload.source_url,
        note=payload.note,
    )


def update_property(db: Session, row: Property, payload: PropertyUpdate) -> Property:
    """PROP-04 is the only entry that may change status."""
    sent = payload.model_fields_set
    return repo.update_property(
        db,
        row,
        name=payload.name if "name" in sent else repo.UNSET,
        status=payload.status.value if payload.status is not None and "status" in sent else repo.UNSET,
        source_channel=payload.source_channel if "source_channel" in sent else repo.UNSET,
        source_link=payload.source_url if "source_url" in sent else repo.UNSET,
        note=payload.note if "note" in sent else repo.UNSET,
    )


def derived_counts(db: Session, row: Property) -> tuple[int, int, int]:
    """(material_count, pending_item_count, open_issue_count).

    The two M04 counts come from M04's read-only query; ``open_issue_count``
    remains M09's tracking-only aggregate. This module owns no archive SQL.
    """
    counts = archive_queries.property_derived_counts(db, row.id)
    open_issue_count = repo.count_open_issues(db, row.id)
    return counts.material_count, counts.pending_item_count, open_issue_count


def overview_counts(db: Session, row: Property) -> tuple[dict[str, int], dict[str, int]]:
    """Four archive sections + badge summary from M04's read-only aggregate."""
    counts = archive_queries.property_archive_counts(db, row.id)
    return counts.sections, counts.badges
