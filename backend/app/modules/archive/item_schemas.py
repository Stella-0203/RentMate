"""Public information-item representations. History rows are never edited here."""

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    model_validator,
)

_OFFSET = timezone(timedelta(hours=8))


class ArchiveClaimValue(BaseModel):
    """Final value carried into an archived claim assertion/item."""

    model_config = ConfigDict(extra="forbid")

    value_text: str | None = Field(default=None, max_length=20000)
    value_number: Decimal | None = None
    value_bool: bool | None = None
    value_unit: str | None = Field(default=None, max_length=16)

    @model_validator(mode="after")
    def _one_value(self) -> "ArchiveClaimValue":
        if sum(
            value is not None
            for value in (self.value_text, self.value_number, self.value_bool)
        ) != 1:
            raise ValueError("exactly one value field is required")
        return self


class ArchiveNewItem(BaseModel):
    """Metadata for a new information item created by archiveClaim."""

    model_config = ConfigDict(extra="forbid")

    item_code: str | None = None
    name: str = Field(min_length=1)
    category: str = Field(min_length=1)
    nature: str = Field(min_length=1)
    value_type: Literal["text", "number", "boolean", "enum"]
    unit: str | None = None
    condition_label: str | None = None
    group_id: uuid.UUID | None = None


class ArchiveClaimInput(BaseModel):
    """Internal M04 input for one Claim archive. M07 constructs this.

    Claim metadata is carried at this boundary but is not trusted or written by
    M04; the archive service reads only the final value, source carrier, target,
    and confirmation fields. Older callers may keep using ``item_id``/``value``
    aliases while M07 moves to the prepared contract names.
    """

    model_config = ConfigDict(extra="forbid")

    claim_id: uuid.UUID
    property_id: uuid.UUID
    source_type: Literal["communication", "viewing_observation"]
    communication_version_id: uuid.UUID | None = None
    viewing_observation_id: uuid.UUID | None = None
    claim_type: str | None = None
    content: str | None = None
    excerpt: str = Field(min_length=1)
    locator: dict[str, Any] | None = None
    confidence: Decimal | None = None
    uncertainty_note: str | None = None
    condition_label: str | None = None
    target_item_id: uuid.UUID | None = Field(
        default=None,
        validation_alias=AliasChoices("target_item_id", "item_id"),
    )
    new_item: ArchiveNewItem | None = None
    final_value: ArchiveClaimValue = Field(
        validation_alias=AliasChoices("final_value", "value"),
    )
    expected_item_version: int | None = None
    confirm_replace: bool = False
    asserted_by: uuid.UUID | None = None


class ItemCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    category: str
    nature: str
    value_type: str
    item_code: str | None = None
    value_text: str | None = None
    value_number: Decimal | None = None
    value_unit: str | None = None
    condition_label: str | None = None


class ConfirmValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value_text: str | None = None
    value_number: Decimal | None = None
    value_unit: str | None = None


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int
    value: ConfirmValue | None = None


class VersionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int


class ItemDTO(BaseModel):
    id: uuid.UUID
    property_id: uuid.UUID
    item_code: str | None = None
    name: str
    category: str
    nature: str
    value_type: str
    value_text: str | None = None
    value_number: float | None = None
    value_unit: str | None = None
    value_bool: bool | None = None
    condition_label: str | None = None
    group_id: uuid.UUID | None = None
    confirm_status: str
    has_open_difference: bool
    source_status: str
    baseline_value_text: str | None = None
    baseline_value_number: float | None = None
    baseline_value_bool: bool | None = None
    baseline_value_unit: str | None = None
    assertion_count: int
    version: int
    updated_at: datetime

    @field_serializer("updated_at")
    def _updated(self, value: datetime) -> str:
        return _format_time(value)


class ArchiveClaimResult(BaseModel):
    """M04 result for one successful Claim archive."""

    item: ItemDTO
    assertion_id: uuid.UUID
    created_item: bool
    baseline_changed: bool


# Prepared-contract aliases used by the M07 dispose design.
NewItemInput = ArchiveNewItem
ItemValueInput = ArchiveClaimValue


class AssertionDTO(BaseModel):
    id: uuid.UUID
    item_id: uuid.UUID
    source_type: str
    carrier_id: uuid.UUID | None = None
    excerpt: str | None = None
    locator: dict[str, Any] | None = None
    source_status: str
    is_baseline: bool


class DifferenceAssertionDTO(AssertionDTO):
    role: str


class ValueSnapshot(BaseModel):
    excerpt: str | None = None
    value_text: str | None = None
    value_number: float | None = None
    value_bool: bool | None = None
    value_unit: str | None = None


class HistoryDTO(BaseModel):
    id: int
    item_id: uuid.UUID
    event_type: str
    before_value: ValueSnapshot | None = None
    after_value: ValueSnapshot | None = None
    actor: str
    created_at: datetime

    @field_serializer("created_at")
    def _created(self, value: datetime) -> str:
        return _format_time(value)


class RecheckSource(BaseModel):
    source_type: str
    carrier_id: uuid.UUID | None = None


class RecheckContext(BaseModel):
    baseline: ValueSnapshot
    source: RecheckSource
    before: ValueSnapshot
    after: ValueSnapshot


class ItemDetail(ItemDTO):
    assertions: list[AssertionDTO]
    recheck_context: RecheckContext | None = None


class ItemPage(BaseModel):
    items: list[ItemDTO]
    page: int
    size: int
    total: int


class MaterialClaims(BaseModel):
    """MAT-08: the information items one material produced. Not paged; not ExtractedClaim rows."""

    items: list[ItemDTO]


class HistoryPage(BaseModel):
    items: list[HistoryDTO]


class DifferenceDTO(BaseModel):
    id: uuid.UUID
    item_id: uuid.UUID
    status: str
    resolution_type: str | None = None
    resolution_note: str | None = None
    assertions: list[DifferenceAssertionDTO]
    opened_at: datetime
    resolved_at: datetime | None = None

    @field_serializer("opened_at", "resolved_at")
    def _times(self, value: datetime | None) -> str | None:
        if value is None:
            return None
        return _format_time(value)


class DifferencePage(BaseModel):
    items: list[DifferenceDTO]


class ResolveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: str
    version: int
    note: str | None = None
    conditions: list[str] | None = None


class ResolveResult(BaseModel):
    difference: DifferenceDTO
    item: ItemDTO
    sibling_items: list[ItemDTO] | None = None


class RecheckSide(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value_text: str | None = None
    value_number: Decimal | None = None
    value_bool: bool | None = None
    value_unit: str | None = None
    condition_label: str | None = None


class RecheckSibling(RecheckSide):
    name: str | None = None


class RecheckPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value_text: str | None = None
    value_number: Decimal | None = None
    value_bool: bool | None = None
    value_unit: str | None = None
    condition_label: str | None = None
    note: str | None = None
    original: RecheckSide | None = None
    sibling: RecheckSibling | None = None


class RecheckIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: str
    version: int
    payload: RecheckPayload | None = None


class RecheckResult(BaseModel):
    items: list[ItemDTO]


class EffectiveValueView(ItemDTO):
    """One non-excluded item plus the flags comparison still has to interpret.

    ``effective`` is true only for a confirmed item with no open difference.
    Pending, recheck, and a confirmed item that still has an open difference
    stay in the view and stay false.
    """

    has_available_source: bool
    has_baseline: bool
    effective: bool


class ComparisonInputState(BaseModel):
    """Read-only summary used by comparison stale checks.

    Count and maximum ``updated_at`` are computed over non-excluded items only.
    """

    property_id: uuid.UUID
    item_count: int
    max_updated_at: datetime | None = None


class CatalogEntry(BaseModel):
    """Open catalog fields already stored on an information item."""

    item_code: str | None = None
    name: str
    category: str
    nature: str
    value_type: str


class ExtractContext(BaseModel):
    """Read-only extract_material input. It does not carry a match result."""

    material_id: uuid.UUID
    material_type: str
    title: str
    mime_type: str | None = None
    origin: str
    property_ids: list[uuid.UUID]
    text_present: bool
    truncated: bool
    total_characters: int
    provided_characters: int
    text: str | None = None
    catalog: list[CatalogEntry]
    values: list[EffectiveValueView]


def _format_time(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(_OFFSET).isoformat(timespec="seconds")
