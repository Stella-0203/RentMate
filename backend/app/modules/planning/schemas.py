"""Planning module API schemas.

Field names, lengths, and enums mirror API_CONTRACT_V1 §2.2/§3.2/§3.3 and the
column mapping in §3.0 (city->target_city, kind->constraint_type,
value_number->value_num). Validation failures surface as 422 VALIDATION_FAILED
(ERROR_CODE_V1 §2). expected_start_date/expected_end_date exist as phase-4
columns but are not part of the PlanDTO, so the API neither accepts nor
returns them.
"""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RequirementKind(StrEnum):
    """Contract §3.3: hard/preference only."""

    HARD = "hard"
    PREFERENCE = "preference"


class RequirementStatus(StrEnum):
    """Contract §3.3. shelved -> active is rejected this sprint (409)."""

    ACTIVE = "active"
    SHELVED = "shelved"
    DELETED = "deleted"


class PlanCreate(BaseModel):
    """POST /plans body. Contract §3.2: name 1-80; city/area/note nullable."""

    name: str = Field(min_length=1, max_length=80)
    city: str | None = Field(default=None, max_length=80)
    area: str | None = Field(default=None, max_length=120)
    note: str | None = None


class PlanUpdate(BaseModel):
    """PATCH /plans/{plan_id} body. Partial update, every field optional."""

    name: str | None = Field(default=None, min_length=1, max_length=80)
    city: str | None = Field(default=None, max_length=80)
    area: str | None = Field(default=None, max_length=120)
    note: str | None = None

    @field_validator("name", mode="before")
    @classmethod
    def _name_is_not_nullable(cls, value: object) -> object:
        """Absent name keeps the column; explicit null is a 422, never a 500."""

        if value is None:
            raise ValueError("name cannot be null")
        return value


class PlanDTO(BaseModel):
    """GET /plans and GET /plans/{plan_id} response. Contract §3.2.

    requirement_count counts active requirements only ("派生，仅 active").
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    city: str | None = None
    area: str | None = None
    note: str | None = None
    is_demo: bool
    requirement_count: int
    property_count: int
    created_at: datetime
    updated_at: datetime


class RequirementCreate(BaseModel):
    """POST /plans/{plan_id}/requirements body. Contract §3.3.

    dimension is required on create (1-32; the phase-4 column is NOT NULL).
    status is server-managed: a new requirement always starts active.
    """

    name: str = Field(min_length=1, max_length=80)
    kind: RequirementKind
    dimension: str = Field(min_length=1, max_length=32)
    content: str | None = Field(default=None, max_length=2000)
    unit: str | None = Field(default=None, max_length=16)
    operator: str | None = Field(default=None, max_length=8)
    value_number: float | None = None
    value_text: str | None = None
    item_code: str | None = Field(default=None, max_length=64)
    importance: int | None = Field(default=None, ge=1, le=3)


class RequirementUpdate(BaseModel):
    """PATCH /requirements/{rid} body (modify or shelve).

    status=shelved shelves the requirement. Moving shelved back to active is
    rejected by the service layer with 409 STATE_ILLEGAL; deletion goes
    through DELETE /requirements/{rid} (REQ-04), never through PATCH.
    """

    name: str | None = Field(default=None, min_length=1, max_length=80)
    kind: RequirementKind | None = None
    dimension: str | None = Field(default=None, min_length=1, max_length=32)
    content: str | None = Field(default=None, max_length=2000)
    unit: str | None = Field(default=None, max_length=16)
    operator: str | None = Field(default=None, max_length=8)
    value_number: float | None = None
    value_text: str | None = None
    item_code: str | None = Field(default=None, max_length=64)
    importance: int | None = Field(default=None, ge=1, le=3)
    status: RequirementStatus | None = None

    @field_validator("name", "dimension", mode="before")
    @classmethod
    def _required_text_is_not_nullable(cls, value: object) -> object:
        """Absent keeps the column; explicit null is a 422, never a 500."""

        if value is None:
            raise ValueError("field cannot be null")
        return value

    @field_validator("kind", "status", mode="before")
    @classmethod
    def _required_choice_is_not_nullable(cls, value: object) -> object:
        """kind/status are NOT NULL; explicit null must not be silently ignored."""

        if value is None:
            raise ValueError("field cannot be null")
        return value


class RequirementDTO(BaseModel):
    """Requirement list/detail response. Contract §3.3."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    plan_id: UUID
    name: str
    content: str | None = None
    kind: RequirementKind
    dimension: str
    unit: str | None = None
    operator: str | None = None
    value_number: float | None = None
    value_text: str | None = None
    item_code: str | None = None
    importance: int | None = None
    status: RequirementStatus
    created_at: datetime
    updated_at: datetime


# --- ORM -> API conversion -------------------------------------------------
# The ORM uses phase-4 column names while the DTOs use contract names;
# ConfigDict(from_attributes=True) alone cannot bridge them, so convert
# explicitly (same pattern as archive/schemas.py::material_dto).


def plan_dto(
    row: object, *, requirement_count: int, property_count: int
) -> PlanDTO:
    """Build a PlanDTO from a RentalPlan row plus derived counts."""
    return PlanDTO(
        id=row.id,
        name=row.name,
        city=row.target_city,
        area=row.target_area,
        note=row.note,
        is_demo=row.is_demo,
        requirement_count=requirement_count,
        property_count=property_count,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def requirement_dto(row: object) -> RequirementDTO:
    """Build a RequirementDTO from a Requirement row.

    value_num is Numeric(14,4) (Decimal) in the DB; the contract exposes a
    JSON number, so convert to float at the boundary.
    """
    value = row.value_num
    return RequirementDTO(
        id=row.id,
        plan_id=row.plan_id,
        name=row.name,
        content=row.description,
        kind=RequirementKind(row.constraint_type),
        dimension=row.dimension,
        unit=row.unit,
        operator=row.operator,
        value_number=None if value is None else float(value),
        value_text=row.value_text,
        item_code=row.item_code,
        importance=row.importance,
        status=RequirementStatus(row.status),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )
