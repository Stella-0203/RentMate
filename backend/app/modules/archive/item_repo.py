"""Persistence for information items. Callers own the transaction."""

import uuid
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import import_all_models
from app.modules.archive.item_models import (
    DifferenceRecord,
    DifferenceRecordAssertion,
    InformationHistory,
    InformationItem,
    SourceAssertion,
)

import_all_models()


def lock_item(db: Session, item_id: uuid.UUID) -> InformationItem | None:
    return db.scalar(select(InformationItem).where(InformationItem.id == item_id).with_for_update())


def item_owner(db: Session, item_id: uuid.UUID) -> uuid.UUID | None:
    from app.modules.planning.models import RentalPlan
    from app.modules.property.models import Property

    return db.scalar(
        select(RentalPlan.user_id)
        .join(Property, Property.plan_id == RentalPlan.id)
        .join(InformationItem, InformationItem.property_id == Property.id)
        .where(InformationItem.id == item_id)
    )


def property_plan(db: Session, property_id: uuid.UUID) -> uuid.UUID | None:
    from app.modules.property.models import Property

    return db.scalar(select(Property.plan_id).where(Property.id == property_id))


def list_items(
    db: Session,
    property_id: uuid.UUID,
    *,
    confirm_status: str | None,
    category: str | None,
    offset: int,
    limit: int,
) -> tuple[list[InformationItem], int]:
    filters = [InformationItem.property_id == property_id]
    if confirm_status is not None:
        filters.append(InformationItem.confirm_status == confirm_status)
    if category is not None:
        filters.append(InformationItem.category == category)
    total = int(db.scalar(select(func.count()).select_from(InformationItem).where(*filters)) or 0)
    rows = list(
        db.scalars(
            select(InformationItem)
            .where(*filters)
            .order_by(
                InformationItem.category.asc(),
                InformationItem.group_id.asc().nulls_last(),
                InformationItem.item_code.asc().nulls_last(),
                InformationItem.created_at.asc(),
            )
            .offset(offset)
            .limit(limit)
        )
    )
    return rows, total


def list_non_excluded_items(db: Session, property_id: uuid.UUID) -> list[InformationItem]:
    """All items a comparison may see. Excluded rows stay out. No lock."""

    return list(
        db.scalars(
            select(InformationItem)
            .where(
                InformationItem.property_id == property_id,
                InformationItem.confirm_status != "excluded",
            )
            .order_by(
                InformationItem.category.asc(),
                InformationItem.group_id.asc().nulls_last(),
                InformationItem.item_code.asc().nulls_last(),
                InformationItem.created_at.asc(),
            )
        )
    )


def snapshot_items(db: Session, property_id: uuid.UUID) -> list[tuple[InformationItem, int, int, bool]]:
    """All items plus assertion/open-difference state in one SQL statement.

    M08 uses this for a create/recheck snapshot. The caller has already
    validated property ownership; this is a read-only bulk query and does not
    lock rows. Returning stats with each row avoids mixing item reads with
    later assertion/difference queries.
    """

    total = (
        select(func.count())
        .select_from(SourceAssertion)
        .where(SourceAssertion.item_id == InformationItem.id)
        .scalar_subquery()
    )
    available = (
        select(func.count())
        .select_from(SourceAssertion)
        .where(
            SourceAssertion.item_id == InformationItem.id,
            SourceAssertion.source_status == "available",
        )
        .scalar_subquery()
    )
    has_open = (
        select(DifferenceRecord.id)
        .where(
            DifferenceRecord.item_id == InformationItem.id,
            DifferenceRecord.status == "open",
        )
        .exists()
    )
    rows = db.execute(
        select(
            InformationItem,
            total.label("assertion_total"),
            available.label("assertion_available"),
            has_open.label("has_open_difference"),
        )
        .where(InformationItem.property_id == property_id)
        .order_by(
            InformationItem.category.asc(),
            InformationItem.group_id.asc().nulls_last(),
            InformationItem.item_code.asc().nulls_last(),
            InformationItem.created_at.asc(),
            InformationItem.id.asc(),
        )
    ).all()
    return [
        (item, int(total_count), int(available_count), bool(open_now))
        for item, total_count, available_count, open_now in rows
    ]


def assertions_for(db: Session, item_id: uuid.UUID) -> list[SourceAssertion]:
    return list(
        db.scalars(
            select(SourceAssertion)
            .where(SourceAssertion.item_id == item_id)
            .order_by(SourceAssertion.created_at.asc(), SourceAssertion.id.asc())
        )
    )


def assertion_stats(db: Session, item_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, tuple[int, int]]:
    if not item_ids:
        return {}
    rows = db.execute(
        select(
            SourceAssertion.item_id,
            func.count(),
            func.count().filter(SourceAssertion.source_status == "available"),
        )
        .where(SourceAssertion.item_id.in_(item_ids))
        .group_by(SourceAssertion.item_id)
    )
    return {item_id: (int(total), int(available)) for item_id, total, available in rows}


def open_difference_ids(db: Session, item_ids: Sequence[uuid.UUID]) -> set[uuid.UUID]:
    if not item_ids:
        return set()
    return set(
        db.scalars(
            select(DifferenceRecord.item_id).where(
                DifferenceRecord.item_id.in_(item_ids),
                DifferenceRecord.status == "open",
            )
        )
    )


def history_for(db: Session, item_id: uuid.UUID) -> list[InformationHistory]:
    return list(
        db.scalars(
            select(InformationHistory)
            .where(InformationHistory.item_id == item_id)
            .order_by(InformationHistory.created_at.asc(), InformationHistory.id.asc())
        )
    )


def difference_by_id(db: Session, difference_id: uuid.UUID) -> DifferenceRecord | None:
    return db.get(DifferenceRecord, difference_id)


def lock_open_difference(db: Session, item_id: uuid.UUID) -> DifferenceRecord | None:
    return db.scalar(
        select(DifferenceRecord)
        .where(DifferenceRecord.item_id == item_id, DifferenceRecord.status == "open")
        .with_for_update()
    )


def assertion_by_dedupe(db: Session, dedupe_key: str) -> SourceAssertion | None:
    return db.scalar(select(SourceAssertion).where(SourceAssertion.dedupe_key == dedupe_key))


def assertion_by_origin_claim(db: Session, claim_id: uuid.UUID) -> SourceAssertion | None:
    return db.scalar(
        select(SourceAssertion).where(SourceAssertion.origin_claim_id == claim_id)
    )


def link_for(db: Session, difference_id: uuid.UUID, assertion_id: uuid.UUID) -> DifferenceRecordAssertion | None:
    return db.scalar(
        select(DifferenceRecordAssertion).where(
            DifferenceRecordAssertion.difference_id == difference_id,
            DifferenceRecordAssertion.assertion_id == assertion_id,
        )
    )


def has_challenger(db: Session, difference_id: uuid.UUID) -> bool:
    found = db.scalar(
        select(DifferenceRecordAssertion.id).where(
            DifferenceRecordAssertion.difference_id == difference_id,
            DifferenceRecordAssertion.role == "challenger",
        )
    )
    return found is not None


def differences_for(db: Session, item_id: uuid.UUID) -> list[DifferenceRecord]:
    return list(
        db.scalars(
            select(DifferenceRecord)
            .where(DifferenceRecord.item_id == item_id)
            .order_by(DifferenceRecord.opened_at.asc(), DifferenceRecord.id.asc())
        )
    )


def difference_links(db: Session, difference_id: uuid.UUID) -> list[DifferenceRecordAssertion]:
    return list(
        db.scalars(
            select(DifferenceRecordAssertion)
            .where(DifferenceRecordAssertion.difference_id == difference_id)
            .order_by(DifferenceRecordAssertion.added_at.asc(), DifferenceRecordAssertion.id.asc())
        )
    )


def available_material_assertions(db: Session, material_id: uuid.UUID) -> list[SourceAssertion]:
    return list(
        db.scalars(
            select(SourceAssertion).where(
                SourceAssertion.material_id == material_id,
                SourceAssertion.source_status == "available",
            )
        )
    )


def count_other_available_sources(db: Session, item_id: uuid.UUID, material_id: uuid.UUID) -> int:
    """Count available assertions that are not carried by this material.

    A null material id is another source. Callers use this after locking the item.
    """

    found = db.scalar(
        select(func.count())
        .select_from(SourceAssertion)
        .where(
            SourceAssertion.item_id == item_id,
            SourceAssertion.source_status == "available",
            SourceAssertion.material_id.is_distinct_from(material_id),
        )
    )
    return int(found or 0)


def items_for_material(db: Session, material_id: uuid.UUID) -> list[InformationItem]:
    """Every item this material currently supports, in the ITEM-01 order. No owner filter.

    The carrier CHECK makes an assertion that carries a material id a material
    assertion, so communication, viewing, and manual sources cannot leak in.
    """
    item_ids = sorted({row.item_id for row in available_material_assertions(db, material_id)})
    if not item_ids:
        return []
    return list(
        db.scalars(
            select(InformationItem)
            .where(InformationItem.id.in_(item_ids))
            .order_by(
                InformationItem.category.asc(),
                InformationItem.group_id.asc().nulls_last(),
                InformationItem.item_code.asc().nulls_last(),
                InformationItem.created_at.asc(),
                InformationItem.id.asc(),
            )
        )
    )


def add(db: Session, row: object) -> None:
    db.add(row)
    db.flush()
