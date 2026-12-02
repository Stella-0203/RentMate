"""M02 RequirementQuery read-only boundary tests."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.modules.planning import service
from app.modules.planning.models import Requirement
from app.modules.planning.queries import RequirementQuery
from app.modules.planning.schemas import (
    PlanCreate,
    RequirementCreate,
    RequirementDTO,
    RequirementKind,
    RequirementStatus,
    RequirementUpdate,
)
from app.shared.errors import AppError
from tests import _m02m03_support as support


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _plan(db, user, name="m02m03-query-plan"):
    support.provision_user(user)
    return service.create_plan(
        db, user.id, PlanCreate(name=name, city=None, area=None, note=None)
    )


def _requirement(db, plan, name, kind="hard"):
    return service.create_requirement(
        db,
        plan,
        RequirementCreate(name=name, kind=kind, dimension="测试"),
    )


def test_for_plan_returns_active_hard_and_preference_dtos():
    user = support.new_user()
    with support.db_session() as db:
        plan = _plan(db, user)
        hard = _requirement(db, plan, "硬性", "hard")
        preference = _requirement(db, plan, "偏好", "preference")
        db.commit()

        result = RequirementQuery.for_plan(db, plan.id, user.id)
        assert isinstance(result, tuple)
        assert {dto.id for dto in result} == {hard.id, preference.id}
        assert {dto.kind for dto in result} == {
            RequirementKind.HARD,
            RequirementKind.PREFERENCE,
        }
        assert all(isinstance(dto, RequirementDTO) for dto in result)
        assert all(not isinstance(dto, Requirement) for dto in result)
        assert all(dto.status is RequirementStatus.ACTIVE for dto in result)


def test_for_plan_excludes_shelved_and_deleted():
    user = support.new_user()
    with support.db_session() as db:
        plan = _plan(db, user)
        active = _requirement(db, plan, "保留")
        shelved = _requirement(db, plan, "暂搁")
        deleted = _requirement(db, plan, "删除")
        service.patch_requirement(
            db, shelved, RequirementUpdate(status=RequirementStatus.SHELVED)
        )
        service.delete_requirement(db, deleted)
        db.commit()

        result = RequirementQuery.for_plan(db, plan.id, user.id)
        assert [dto.id for dto in result] == [active.id]


def test_for_plan_is_scoped_to_plan():
    user = support.new_user()
    with support.db_session() as db:
        first_plan = _plan(db, user, "m02m03-query-plan-1")
        second_plan = _plan(db, user, "m02m03-query-plan-2")
        first = _requirement(db, first_plan, "第一计划")
        second = _requirement(db, second_plan, "第二计划")
        db.commit()

        first_result = RequirementQuery.for_plan(db, first_plan.id, user.id)
        second_result = RequirementQuery.for_plan(db, second_plan.id, user.id)
        assert [dto.id for dto in first_result] == [first.id]
        assert [dto.id for dto in second_result] == [second.id]


def test_for_plan_empty_plan_returns_empty_tuple():
    user = support.new_user()
    with support.db_session() as db:
        plan = _plan(db, user)
        db.commit()

        assert RequirementQuery.for_plan(db, plan.id, user.id) == ()


def test_for_plan_missing_and_foreign_plan_are_overreach():
    owner = support.new_user()
    with support.db_session() as db:
        plan = _plan(db, owner)
        db.commit()

        for plan_id, user_id in (
            (uuid.uuid4(), owner.id),
            (plan.id, uuid.uuid4()),
        ):
            with pytest.raises(AppError) as exc:
                RequirementQuery.for_plan(db, plan_id, user_id)
            assert exc.value.code == "OVERREACH"
            assert exc.value.message == "资源不存在"


def test_for_plan_orders_by_created_at_then_id():
    user = support.new_user()
    with support.db_session() as db:
        plan = _plan(db, user)
        first = _requirement(db, plan, "同时间-A")
        second = _requirement(db, plan, "同时间-B")
        early = _requirement(db, plan, "更早")
        same_time = datetime(2026, 1, 1, tzinfo=timezone.utc)
        first.created_at = same_time
        second.created_at = same_time
        early.created_at = same_time - timedelta(days=1)
        db.commit()

        result = RequirementQuery.for_plan(db, plan.id, user.id)
        assert [dto.id for dto in result] == [early.id] + sorted(
            [first.id, second.id]
        )


def test_for_plan_returns_full_requirement_dto():
    user = support.new_user()
    with support.db_session() as db:
        plan = _plan(db, user)
        row = service.create_requirement(
            db,
            plan,
            RequirementCreate(
                name="预算",
                kind="preference",
                dimension="租金",
                content="含家具",
                unit="元",
                operator="<=",
                value_number=4500.5,
                value_text="四千五",
                item_code="rent",
                importance=2,
            ),
        )
        db.commit()

        dto = RequirementQuery.for_plan(db, plan.id, user.id)[0]
        assert dto.id == row.id
        assert dto.plan_id == plan.id
        assert dto.name == "预算"
        assert dto.content == "含家具"
        assert dto.kind is RequirementKind.PREFERENCE
        assert dto.dimension == "租金"
        assert dto.unit == "元"
        assert dto.operator == "<="
        assert dto.value_number == 4500.5
        assert dto.value_text == "四千五"
        assert dto.item_code == "rent"
        assert dto.importance == 2
        assert dto.status is RequirementStatus.ACTIVE
        assert dto.created_at is not None and dto.updated_at is not None


def test_for_plan_is_read_only(monkeypatch):
    user = support.new_user()
    with support.db_session() as db:
        plan = _plan(db, user)
        row = _requirement(db, plan, "只读")
        db.commit()
        before_count = db.scalar(select(func.count()).select_from(Requirement))
        before_updated = row.updated_at

        monkeypatch.setattr(
            db, "commit", lambda: pytest.fail("RequirementQuery committed")
        )
        result = RequirementQuery.for_plan(db, plan.id, user.id)
        assert len(result) == 1
        assert db.scalar(select(func.count()).select_from(Requirement)) == before_count
        db.expire_all()
        stored = db.get(Requirement, row.id)
        assert stored is not None
        assert stored.updated_at == before_updated
