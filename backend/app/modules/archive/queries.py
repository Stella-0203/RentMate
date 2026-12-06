"""Read-only M04 aggregates consumed by M03.

The property module owns the overview response shape; this module owns the
archive-side definitions of material count, item sections and badges. Keeping
the SQL here prevents M03 from growing a second interpretation of M04 state.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.archive.item_models import DifferenceRecord, InformationItem, SourceAssertion
from app.modules.archive.models import Material, MaterialLink


@dataclass(frozen=True)
class PropertyArchiveCounts:
    """Counts used by both the property card and the archive overview."""

    material_count: int
    pending_item_count: int
    sections: dict[str, int]
    badges: dict[str, int]


@dataclass(frozen=True)
class PropertyDerivedCounts:
    """The two M04 counts shown on a property card."""

    material_count: int
    pending_item_count: int


_SECTION_STATUSES = ("pending", "confirmed", "recheck", "excluded")


def property_derived_counts(db: Session, property_id: uuid.UUID) -> PropertyDerivedCounts:
    """Return the two M04 counts needed on the property list/detail card."""

    material_count = int(
        db.scalar(
            select(func.count(func.distinct(Material.id)))
            .select_from(MaterialLink)
            .join(Material, Material.id == MaterialLink.material_id)
            .where(
                MaterialLink.target_type == "property",
                MaterialLink.target_id == property_id,
                MaterialLink.unlinked_at.is_(None),
                Material.deleted_at.is_(None),
            )
        )
        or 0
    )
    pending_item_count = int(
        db.scalar(
            select(func.count())
            .select_from(InformationItem)
            .where(
                InformationItem.property_id == property_id,
                InformationItem.confirm_status == "pending",
            )
        )
        or 0
    )
    return PropertyDerivedCounts(
        material_count=material_count,
        pending_item_count=pending_item_count,
    )



def property_archive_counts(db: Session, property_id: uuid.UUID) -> PropertyArchiveCounts:
    """Return all M04-owned counts for one property in one read-only call.

    ``source_unavailable`` deliberately counts deleted assertion rows, not
    distinct items. M03 renders that number as a source-row summary badge; the
    unit is documented in the API contract and must not be changed implicitly.
    """

    rows = db.execute(
        select(InformationItem.confirm_status, func.count())
        .where(InformationItem.property_id == property_id)
        .group_by(InformationItem.confirm_status)
    ).all()
    sections = {status: 0 for status in _SECTION_STATUSES}
    for status, count in rows:
        if status in sections:
            sections[status] = int(count)

    material_count = int(
        db.scalar(
            select(func.count(func.distinct(Material.id)))
            .select_from(MaterialLink)
            .join(Material, Material.id == MaterialLink.material_id)
            .where(
                MaterialLink.target_type == "property",
                MaterialLink.target_id == property_id,
                MaterialLink.unlinked_at.is_(None),
                Material.deleted_at.is_(None),
            )
        )
        or 0
    )

    difference = int(
        db.scalar(
            select(func.count(func.distinct(InformationItem.id)))
            .select_from(DifferenceRecord)
            .join(InformationItem, InformationItem.id == DifferenceRecord.item_id)
            .where(
                InformationItem.property_id == property_id,
                InformationItem.confirm_status != "excluded",
                DifferenceRecord.status == "open",
            )
        )
        or 0
    )

    source_unavailable = int(
        db.scalar(
            select(func.count())
            .select_from(SourceAssertion)
            .join(InformationItem, InformationItem.id == SourceAssertion.item_id)
            .where(
                InformationItem.property_id == property_id,
                SourceAssertion.source_status == "deleted",
            )
        )
        or 0
    )

    return PropertyArchiveCounts(
        material_count=material_count,
        pending_item_count=sections["pending"],
        sections=sections,
        badges={
            "difference": difference,
            "recheck": sections["recheck"],
            "source_unavailable": source_unavailable,
        },
    )


__all__ = [
    "PropertyArchiveCounts",
    "PropertyDerivedCounts",
    "property_archive_counts",
    "property_derived_counts",
]
