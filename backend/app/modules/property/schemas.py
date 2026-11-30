"""Property module API schemas.

Shapes mirror API_CONTRACT_V1 §2.3/§3.4 and the fixtures
mock/fixtures/properties_list.json + property_overview.json (the response
assertion baseline per 03_测试方案与用例 §4). source_url maps to the
phase-4 column source_link (§3.0). PropertyDTO carries no timestamps: the
contract §3.4 table and the fixtures omit them, unlike PlanDTO.
"""

from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class PropertyStatus(StrEnum):
    """Phase-4 §3.3.1 four states. User-set only, no automatic transitions."""

    TO_LEARN = "to_learn"
    CONSIDERING = "considering"
    ABANDONED = "abandoned"
    SIGNED = "signed"


class PropertyCreate(BaseModel):
    """POST /plans/{plan_id}/properties body. Lightweight create (M03 spec §7):
    only name is required, and there is deliberately no status field — every
    property starts at to_learn."""

    name: str = Field(min_length=1, max_length=120)  # phase-4 column varchar(120)
    source_channel: str | None = Field(default=None, max_length=80)
    source_url: str | None = None
    note: str | None = None


class PropertyUpdate(BaseModel):
    """PATCH /properties/{pid} body — PROP-04, the only entry that may change
    status (01 doc §4.3). plan_id is fixed at creation and absent here."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    status: PropertyStatus | None = None
    source_channel: str | None = Field(default=None, max_length=80)
    source_url: str | None = None
    note: str | None = None


class PropertyDTO(BaseModel):
    """Property list item / detail. Contract §3.4 + properties_list.json."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    plan_id: UUID
    name: str
    source_channel: str | None = None
    source_url: str | None = None
    status: PropertyStatus
    material_count: int
    pending_item_count: int
    open_issue_count: int


class OverviewSections(BaseModel):
    """The four archive sections (contract §3.4)."""

    pending: int
    confirmed: int
    recheck: int
    excluded: int


class OverviewBadges(BaseModel):
    """Badge summary shown on F12 (contract §3.4)."""

    difference: int
    recheck: int
    source_unavailable: int


class PropertyOverviewDTO(BaseModel):
    """GET /properties/{pid}/overview. Pure aggregation of M04/M09 results;
    no business logic of its own (M03 spec §9)."""

    property_id: UUID
    sections: OverviewSections
    badges: OverviewBadges


# --- ORM -> API conversion -------------------------------------------------
# The ORM uses phase-4 column names while the DTOs use contract names;
# convert explicitly (same pattern as archive/schemas.py::material_dto).
# PropertyDTO deliberately carries no timestamps (contract §3.4 / fixtures).


def property_dto(
    row: object,
    *,
    material_count: int,
    pending_item_count: int,
    open_issue_count: int = 0,
) -> PropertyDTO:
    """Build a PropertyDTO from a Property row plus derived counts.

    ``open_issue_count`` defaults to 0: the issues table does not exist yet
    (M09 migration pending). TODO(M09): replace with a real COUNT once the
    issues table lands; keep the four-state 'tracking' definition in sync.
    """
    return PropertyDTO(
        id=row.id,
        plan_id=row.plan_id,
        name=row.name,
        source_channel=row.source_channel,
        source_url=row.source_link,
        status=PropertyStatus(row.status),
        material_count=material_count,
        pending_item_count=pending_item_count,
        open_issue_count=open_issue_count,
    )


def overview_dto(
    property_id,
    *,
    sections: dict[str, int],
    badges: dict[str, int],
) -> PropertyOverviewDTO:
    """Build the F12 overview aggregation (M04/M09 results only)."""
    return PropertyOverviewDTO(
        property_id=property_id,
        sections=OverviewSections(**sections),
        badges=OverviewBadges(**badges),
    )

