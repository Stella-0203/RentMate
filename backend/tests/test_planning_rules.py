"""Layer-1 unit tests for planning rules and schemas (no database).

Rule expectations come from API_CONTRACT_V1 §2.2/§3.3, the M02 module spec,
and test cases TC-REQ-01/TC-REQ-02 in 03_测试方案与用例 §7.2.
"""

import pytest
from pydantic import ValidationError

from app.modules.planning.schemas import (
    PlanCreate,
    PlanUpdate,
    RequirementCreate,
    RequirementKind,
    RequirementStatus,
    RequirementUpdate,
)
from app.modules.planning.service import (
    RequirementRuleError,
    check_requirement_editable,
    check_status_transition,
    is_effective,
)


# --- status transitions (service rules -> 409 STATE_ILLEGAL path) ---------


def test_shelving_active_requirement_is_allowed() -> None:
    check_status_transition(RequirementStatus.ACTIVE, RequirementStatus.SHELVED)


def test_plain_modification_without_status_change_is_allowed() -> None:
    check_status_transition(RequirementStatus.ACTIVE, None)
    check_status_transition(RequirementStatus.SHELVED, None)


def test_reactivating_shelved_requirement_is_rejected() -> None:
    # Contract REQ-03: shelved -> active returns 409 this sprint.
    with pytest.raises(RequirementRuleError):
        check_status_transition(RequirementStatus.SHELVED, RequirementStatus.ACTIVE)


def test_deleted_requirement_cannot_be_modified_or_shelved() -> None:
    with pytest.raises(RequirementRuleError):
        check_requirement_editable(RequirementStatus.DELETED)
    with pytest.raises(RequirementRuleError):
        check_status_transition(RequirementStatus.DELETED, RequirementStatus.SHELVED)


def test_patch_cannot_delete_a_requirement() -> None:
    # Deletion is REQ-04 DELETE (soft delete), never PATCH.
    with pytest.raises(RequirementRuleError):
        check_status_transition(RequirementStatus.ACTIVE, RequirementStatus.DELETED)


# --- effective requirements (TC-REQ-02) ------------------------------------


def test_only_active_requirements_feed_new_generations() -> None:
    assert is_effective(RequirementStatus.ACTIVE)
    assert not is_effective(RequirementStatus.SHELVED)
    assert not is_effective(RequirementStatus.DELETED)


# --- schema validation (422 VALIDATION_FAILED path) ------------------------


def test_plan_create_rejects_empty_name() -> None:
    with pytest.raises(ValidationError):
        PlanCreate(name="")


def test_plan_create_rejects_overlong_name() -> None:
    # Contract §3.2: name is 1-80 chars (the DB column is wider; 80 wins).
    with pytest.raises(ValidationError):
        PlanCreate(name="x" * 81)


def test_plan_create_accepts_minimal_body() -> None:
    plan = PlanCreate(name="北京租房")
    assert plan.city is None and plan.area is None and plan.note is None


def test_requirement_create_rejects_out_of_range_importance() -> None:
    # Contract §3.3: importance is 1-3.
    with pytest.raises(ValidationError):
        RequirementCreate(
            name="月租上限",
            kind=RequirementKind.HARD,
            dimension="预算",
            importance=4,
        )


def test_requirement_create_rejects_overlong_dimension() -> None:
    # Contract §3.3: dimension is 1-32 chars and required on create.
    with pytest.raises(ValidationError):
        RequirementCreate(name="通勤", kind=RequirementKind.HARD, dimension="x" * 33)


def test_requirement_create_rejects_unknown_kind() -> None:
    # Only hard/preference exist; anything else is 422, not silently stored.
    with pytest.raises(ValidationError):
        RequirementCreate(name="采光", kind="must_have", dimension="采光")  # type: ignore[arg-type]


def test_requirement_create_defaults_to_minimal_fields() -> None:
    req = RequirementCreate(name="月租上限", kind=RequirementKind.HARD, dimension="预算")
    assert req.importance is None
    assert req.value_number is None
    assert req.item_code is None


# --- PATCH explicit null versus absent -------------------------------------


def test_patch_defaults_are_absent_not_null() -> None:
    assert PlanUpdate().model_fields_set == set()
    assert RequirementUpdate().model_fields_set == set()


def test_plan_update_rejects_explicit_null_name() -> None:
    with pytest.raises(ValidationError):
        PlanUpdate(name=None)


def test_plan_update_allows_nullable_fields_to_clear() -> None:
    update = PlanUpdate(city=None, area=None, note=None)
    assert update.model_fields_set == {"city", "area", "note"}


def test_requirement_update_rejects_null_required_fields() -> None:
    for kwargs in ({"name": None}, {"dimension": None}, {"kind": None}, {"status": None}):
        with pytest.raises(ValidationError):
            RequirementUpdate(**kwargs)


def test_requirement_update_allows_nullable_fields_to_clear() -> None:
    update = RequirementUpdate(
        content=None,
        unit=None,
        operator=None,
        value_number=None,
        value_text=None,
        item_code=None,
        importance=None,
    )
    assert update.model_fields_set == {
        "content",
        "unit",
        "operator",
        "value_number",
        "value_text",
        "item_code",
        "importance",
    }
