"""Planning business rules as pure functions (no database access).

Layer-1 unit-testable per 03_测试方案与用例 §3 (rules without a database).
Database orchestration (repo.py, transaction wiring) lands with migration
batch 0002 together with the requirements table.

Error mapping: RequirementRuleError -> HTTP 409 STATE_ILLEGAL
(ERROR_CODE_V1 §2); field validation lives in schemas.py and maps to 422.
"""

from datetime import datetime, timezone

from app.modules.planning.schemas import RequirementStatus


class RequirementRuleError(Exception):
    """A requirement state change that the contract does not allow.

    The API layer catches this and answers 409 STATE_ILLEGAL.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def check_requirement_editable(status: RequirementStatus) -> None:
    """Any modification of a deleted requirement is illegal (01 doc §4.2: 409)."""
    if status is RequirementStatus.DELETED:
        raise RequirementRuleError("deleted requirement cannot be modified")


def check_status_transition(
    current: RequirementStatus, requested: RequirementStatus | None
) -> None:
    """Validate a PATCH status change. Contract §2.2 REQ-03.

    Allowed: no status field (plain modification), active -> shelved, or the
    same status repeated. Everything else is rejected:
    - shelved -> active: shelving is one-way this sprint (409);
    - shelved -> deleted / active -> deleted: deletion goes through
      DELETE /requirements/{rid} (REQ-04), never PATCH.
    """
    check_requirement_editable(current)
    if requested is None or requested is current:
        return
    if current is RequirementStatus.ACTIVE and requested is RequirementStatus.SHELVED:
        return
    if current is RequirementStatus.SHELVED and requested is RequirementStatus.ACTIVE:
        raise RequirementRuleError("shelved requirement cannot be reactivated")
    raise RequirementRuleError(
        "use DELETE /requirements/{rid} for deletion, not PATCH"
    )


def is_effective(status: RequirementStatus) -> bool:
    """Whether a requirement feeds NEW checklists and comparisons.

    M02 spec §7: shelved and deleted are excluded from new generations while
    historical results are never rewritten (TC-REQ-02).
    """
    return status is RequirementStatus.ACTIVE


# ---------------------------------------------------------------------------
# Transaction orchestration (layer 2). The pure rules above stay untouched;
# everything below composes them with repo calls and owns no SQL of its own.
# ---------------------------------------------------------------------------

import uuid

from sqlalchemy.orm import Session

from app.modules.planning import repo
from app.modules.planning.models import RentalPlan, Requirement
from app.modules.planning.schemas import (
    PlanCreate,
    PlanUpdate,
    RequirementCreate,
    RequirementUpdate,
)
from app.shared.errors import AppError

_MISSING = "资源不存在"
_INVALID = "请求参数不正确"
# deleted is a soft-delete lifecycle state, not a normal list filter.
_LIST_STATUSES = frozenset({"active", "shelved"})


def _overreach() -> AppError:
    """404 for both 'not found' and 'not yours', so callers cannot enumerate."""
    return AppError("OVERREACH", _MISSING)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _quantize_or_422(value: object) -> object:
    """Convert value_number to Numeric(14,4), mapping bad input to 422.

    ``None`` is an explicit clear for nullable value_number; callers still use
    ``repo.UNSET`` when the field is absent from the PATCH body.
    """
    if value is None:
        return None
    try:
        return repo.quantize_value_number(value)
    except repo.ValueNumberError as exc:
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[{"field": "value_number", "issue": "invalid"}],
        ) from exc


def create_plan(db: Session, user_id: uuid.UUID, payload: PlanCreate) -> RentalPlan:
    return repo.create_plan(
        db,
        user_id,
        name=payload.name,
        city=payload.city,
        area=payload.area,
        note=payload.note,
    )


def list_plans(
    db: Session, user_id: uuid.UUID, page: int, size: int
):
    return repo.list_plans(db, user_id, page, size)


def get_owned_plan(db: Session, plan_id: uuid.UUID, user_id: uuid.UUID) -> RentalPlan:
    row = repo.get_plan(db, plan_id, user_id)
    if row is None:
        raise _overreach()
    return row


def update_plan(db: Session, row: RentalPlan, payload: PlanUpdate) -> RentalPlan:
    """PATCH semantics: only fields explicitly sent by the client are applied."""
    sent = payload.model_fields_set
    return repo.update_plan(
        db,
        row,
        name=payload.name if "name" in sent else repo.UNSET,
        city=payload.city if "city" in sent else repo.UNSET,
        area=payload.area if "area" in sent else repo.UNSET,
        note=payload.note if "note" in sent else repo.UNSET,
        updated_at=_now(),
    )


def plan_counts(db: Session, plan_id: uuid.UUID) -> tuple[int, int]:
    """Derived counts: active requirements only, plus all properties."""
    return (
        repo.count_requirements(db, plan_id, active_only=True),
        repo.count_properties(db, plan_id),
    )


def list_requirements(
    db: Session,
    plan: RentalPlan,
    page: int,
    size: int,
    *,
    status: str | None = None,
):
    if status is not None and status not in _LIST_STATUSES:
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[{"field": "status", "issue": "invalid"}],
        )
    return repo.list_requirements(db, plan.id, page, size, status=status)


def create_requirement(
    db: Session, plan: RentalPlan, payload: RequirementCreate
) -> Requirement:
    value = _quantize_or_422(payload.value_number)
    return repo.insert_requirement(
        db,
        plan.id,
        name=payload.name,
        kind=payload.kind.value,
        dimension=payload.dimension,
        content=payload.content,
        unit=payload.unit,
        operator=payload.operator,
        value_number=None if value is repo.UNSET else value,
        value_text=payload.value_text,
        item_code=payload.item_code,
        importance=payload.importance,
    )


def patch_requirement(
    db: Session, row: Requirement, payload: RequirementUpdate
) -> Requirement:
    """Validate state rules before writing; deleted rows are never modified."""
    current = RequirementStatus(row.status)
    requested = (
        RequirementStatus(payload.status) if payload.status is not None else None
    )
    try:
        # check_status_transition also calls check_requirement_editable, so a
        # deleted row is rejected here with no write at all.
        check_status_transition(current, requested)
    except RequirementRuleError as exc:
        raise AppError("STATE_ILLEGAL", exc.message) from exc

    sent = payload.model_fields_set
    value = _quantize_or_422(payload.value_number) if "value_number" in sent else repo.UNSET
    return repo.update_requirement_fields(
        db,
        row,
        name=payload.name if "name" in sent else repo.UNSET,
        kind=payload.kind.value if "kind" in sent else repo.UNSET,
        dimension=payload.dimension if "dimension" in sent else repo.UNSET,
        content=payload.content if "content" in sent else repo.UNSET,
        unit=payload.unit if "unit" in sent else repo.UNSET,
        operator=payload.operator if "operator" in sent else repo.UNSET,
        value_number=value,
        value_text=payload.value_text if "value_text" in sent else repo.UNSET,
        item_code=payload.item_code if "item_code" in sent else repo.UNSET,
        importance=payload.importance if "importance" in sent else repo.UNSET,
        status=payload.status.value if "status" in sent else repo.UNSET,
        updated_at=_now(),
    )


def delete_requirement(db: Session, row: Requirement) -> None:
    """DELETE is the only deletion entry. Repeat deletes answer 409."""
    current = RequirementStatus(row.status)
    if current is RequirementStatus.DELETED:
        raise AppError("STATE_ILLEGAL", "需求已删除")
    repo.soft_delete_requirement(db, row, _now())
