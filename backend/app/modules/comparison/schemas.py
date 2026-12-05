"""M10 API schemas (CMP-01 to CMP-09).

Comparison configuration uses the ComparisonPlan* models. Results are read
from the stored snapshot: ResultDTO/ResultCellDTO never carry M04
``confirm_status`` (P-3), and a multi-candidate cell stays one cell (P-2).
CMP-07 returns GeneratedResultDTO, the same result plus ``replayed``.
"""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer

_OFFSET = timezone(timedelta(hours=8))


def _format_time(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(_OFFSET).isoformat(timespec="seconds")


class ComparisonDimensionDTO(BaseModel):
    name: str
    item_code: str | None = None
    note: str | None = None
    source: Literal["default", "custom"]
    sort_order: int


class ComparisonPlanDTO(BaseModel):
    id: uuid.UUID
    plan_id: uuid.UUID
    name: str
    dimensions: list[ComparisonDimensionDTO]
    property_ids: list[uuid.UUID]


class ComparisonPlanCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    property_ids: list[uuid.UUID] = Field(default_factory=list)


class ComparisonDimensionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    item_code: str | None = Field(default=None, max_length=64)
    note: str | None = None
    source: Literal["default", "custom"]
    sort_order: int = Field(ge=1)


class ComparisonDimensionReplace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dimensions: list[ComparisonDimensionInput]


class ComparisonPropertyAdd(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property_id: uuid.UUID


class ComparisonPlanList(BaseModel):
    items: list[ComparisonPlanDTO]


class ResultCellDTO(BaseModel):
    property_id: uuid.UUID
    info_status: Literal["confirmed", "pending", "no_info", "difference", "not_applicable"]
    match_status: Literal["match", "mismatch", "undetermined"] | None = None
    value: Any = None
    value_display: str
    source_item_id: uuid.UUID | None = None
    source_status: Literal["available", "partial_deleted", "unavailable"]
    evidence_count: int


class ResultColumnDTO(BaseModel):
    property_id: uuid.UUID
    property_name: str


class ResultRowDTO(BaseModel):
    dimension: ComparisonDimensionDTO
    condition_label: str | None = None
    cells: list[ResultCellDTO]


class ResultDTO(BaseModel):
    id: uuid.UUID
    comparison_id: uuid.UUID
    created_at: datetime
    stale: bool
    stale_reason: list[
        Literal["requirement_changed", "item_changed", "dimension_changed"]
    ] = Field(default_factory=list)
    columns: list[ResultColumnDTO]
    rows: list[ResultRowDTO]
    open_issue_count: int

    @field_serializer("created_at")
    def _created(self, value: datetime) -> str:
        return _format_time(value)


class GeneratedResultDTO(ResultDTO):
    replayed: bool


class ResultSummaryDTO(BaseModel):
    id: uuid.UUID
    created_at: datetime
    stale: bool
    stale_reason: list[
        Literal["requirement_changed", "item_changed", "dimension_changed"]
    ] = Field(default_factory=list)

    @field_serializer("created_at")
    def _created(self, value: datetime) -> str:
        return _format_time(value)


class ResultList(BaseModel):
    items: list[ResultSummaryDTO]


__all__ = [
    "ComparisonDimensionDTO",
    "ComparisonDimensionInput",
    "ComparisonDimensionReplace",
    "ComparisonPlanCreate",
    "ComparisonPlanDTO",
    "ComparisonPlanList",
    "ComparisonPropertyAdd",
    "GeneratedResultDTO",
    "ResultCellDTO",
    "ResultColumnDTO",
    "ResultDTO",
    "ResultList",
    "ResultRowDTO",
    "ResultSummaryDTO",
]
