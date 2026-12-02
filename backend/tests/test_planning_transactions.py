"""M02 layer-2 transaction tests against the real database.

Each test provisions its own users/plans, calls the orchestration layer
directly (no HTTP), and cleans up so the suite stays repeatable.
"""

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import text

from app.modules.planning import repo, service
from app.modules.planning.schemas import (
    PlanCreate,
    PlanUpdate,
    RequirementCreate,
    RequirementStatus,
    RequirementUpdate,
)
from app.shared.errors import AppError
from tests import _m02m03_support as support

_OLD = datetime(2020, 1, 1, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _plan(db, user, name="m02m03-plan"):
    support.provision_user(user)
    return service.create_plan(
        db,
        user.id,
        PlanCreate(name=name, city="上海", area="徐汇", note=None),
    )


def test_requirement_list_filters_status_and_uses_filtered_total():
    """REQ-01 status filter; total must describe the filtered set, not a page."""
    user = support.new_user()
    with support.db_session() as db:
        plan = _plan(db, user)
        active_one = service.create_requirement(
            db, plan,
            RequirementCreate(name="预算", kind="hard", dimension="租金"),
        )
        active_two = service.create_requirement(
            db, plan,
            RequirementCreate(name="通勤", kind="hard", dimension="通勤"),
        )
        shelved = service.create_requirement(
            db, plan,
            RequirementCreate(name="宠物", kind="preference", dimension="使用限制"),
        )
        service.patch_requirement(
            db, shelved, RequirementUpdate(status=RequirementStatus.SHELVED)
        )
        db.commit()

        rows, total = service.list_requirements(db, plan, 1, 20, status="active")
        assert total == 2
        assert {row.id for row in rows} == {active_one.id, active_two.id}

        rows, total = service.list_requirements(db, plan, 1, 20, status="shelved")
        assert total == 1
        assert [row.id for row in rows] == [shelved.id]

        rows, total = service.list_requirements(db, plan, 1, 20)
        assert total == 3 and len(rows) == 3

        rows, total = service.list_requirements(db, plan, 1, 1, status="active")
        assert total == 2 and len(rows) == 1

        with pytest.raises(AppError) as exc:
            service.list_requirements(db, plan, 1, 20, status="deleted")
        assert exc.value.code == "VALIDATION_FAILED"


def test_patch_updates_updated_at_only_on_real_change():
    """PATCH timestamps persist on real changes and stay put on no-ops."""
    user = support.new_user()
    with support.db_session() as db:
        plan = _plan(db, user)
        req = service.create_requirement(
            db, plan,
            RequirementCreate(name="预算", kind="hard", dimension="租金", value_number=4500),
        )
        db.commit()

        plan.updated_at = _OLD
        req.updated_at = _OLD
        db.commit()

        service.update_plan(db, plan, PlanUpdate(name="m02m03-plan-renamed"))
        db.commit()
        assert plan.updated_at > _OLD
        db.expire_all()
        stored_plan = db.get(type(plan), plan.id)
        assert stored_plan.updated_at > _OLD

        stored_plan.updated_at = _OLD
        db.commit()
        service.update_plan(db, stored_plan, PlanUpdate())
        db.commit()
        assert stored_plan.updated_at == _OLD

        stored_plan.updated_at = _OLD
        db.commit()
        service.update_plan(db, stored_plan, PlanUpdate(name=stored_plan.name))
        db.commit()
        assert stored_plan.updated_at == _OLD

        stored_req = db.get(type(req), req.id)
        stored_req.updated_at = _OLD
        db.commit()
        service.patch_requirement(db, stored_req, RequirementUpdate(name="预算改"))
        db.commit()
        assert stored_req.updated_at > _OLD
        db.expire_all()
        persisted_req = db.get(type(stored_req), stored_req.id)
        assert persisted_req.updated_at > _OLD

        persisted_req.updated_at = _OLD
        db.commit()
        service.patch_requirement(db, persisted_req, RequirementUpdate())
        db.commit()
        assert persisted_req.updated_at == _OLD

        persisted_req.updated_at = _OLD
        db.commit()
        service.patch_requirement(
            db, persisted_req, RequirementUpdate(name=persisted_req.name)
        )
        db.commit()
        assert persisted_req.updated_at == _OLD


def test_soft_delete_updates_both_timestamps():
    user = support.new_user()
    with support.db_session() as db:
        plan = _plan(db, user)
        req = service.create_requirement(
            db, plan,
            RequirementCreate(name="预算", kind="hard", dimension="租金"),
        )
        db.commit()
        req.updated_at = _OLD
        db.commit()

        service.delete_requirement(db, req)
        db.commit()
        assert req.status == "deleted"
        assert req.updated_at > _OLD
        assert req.deleted_at == req.updated_at

        db.expire_all()
        stored = db.get(type(req), req.id)
        assert stored.updated_at > _OLD
        assert stored.deleted_at == stored.updated_at


def test_multi_plan_isolation_and_counts():
    """TC2-PLAN-01: plans cannot see each other's requirements."""
    user = support.new_user()
    with support.db_session() as db:
        p1 = _plan(db, user, "m02m03-plan-1")
        p2 = _plan(db, user, "m02m03-plan-2")
        service.create_requirement(
            db, p1,
            RequirementCreate(name="预算", kind="hard", dimension="租金", value_number=4500.0),
        )
        service.create_requirement(
            db, p1,
            RequirementCreate(name="朝南", kind="preference", dimension="朝向"),
        )
        service.create_requirement(
            db, p2,
            RequirementCreate(name="通勤", kind="hard", dimension="通勤"),
        )

        r1, t1 = service.list_requirements(db, p1, 1, 20)
        r2, t2 = service.list_requirements(db, p2, 1, 20)
        assert t1 == 2 and t2 == 1
        assert all(row.plan_id == p1.id for row in r1)
        assert all(row.plan_id == p2.id for row in r2)

        assert service.plan_counts(db, p1.id) == (2, 0)
        assert service.plan_counts(db, p2.id) == (1, 0)
        db.commit()


def test_soft_delete_sets_both_fields_and_is_irreversible():
    """TC2-REQ-01: status + deleted_at flip together; deleted rows are frozen."""
    user = support.new_user()
    with support.db_session() as db:
        plan = _plan(db, user)
        req = service.create_requirement(
            db, plan,
            RequirementCreate(name="预算", kind="hard", dimension="租金"),
        )
        service.delete_requirement(db, req)
        db.flush()

        stored = db.get(type(req), req.id)
        assert stored.status == "deleted"
        assert stored.deleted_at is not None
        # Row still exists (soft delete, not a physical DELETE).
        assert stored.id == req.id

        # PATCH on a deleted row raises 409 without writing.
        with pytest.raises(AppError) as exc:
            service.patch_requirement(db, stored, RequirementUpdate(name="改后"))
        assert exc.value.code == "STATE_ILLEGAL"
        assert stored.name == "预算"

        # Repeat DELETE answers 409 STATE_ILLEGAL: deleted is terminal.
        with pytest.raises(AppError) as exc:
            service.delete_requirement(db, stored)
        assert exc.value.code == "STATE_ILLEGAL"
        db.commit()


def test_shelved_to_active_is_rejected():
    """Contract REQ-03: shelving is one-way this sprint."""
    user = support.new_user()
    with support.db_session() as db:
        plan = _plan(db, user)
        req = service.create_requirement(
            db, plan,
            RequirementCreate(name="宠物", kind="hard", dimension="使用限制"),
        )
        service.patch_requirement(
            db, req, RequirementUpdate(status=RequirementStatus.SHELVED)
        )
        assert req.status == "shelved"
        with pytest.raises(AppError) as exc:
            service.patch_requirement(
                db, req, RequirementUpdate(status=RequirementStatus.ACTIVE)
            )
        assert exc.value.code == "STATE_ILLEGAL"
        assert req.status == "shelved"
        db.commit()


def test_db_check_rejects_invalid_rows():
    """TC2-REQ-02: DB constraints are the last line of defence."""
    user = support.new_user()
    with support.db_session() as db:
        plan = _plan(db, user)
        db.commit()
        bad_rows = [
            # name, dimension, constraint_type, importance, status, deleted_at
            ("bad-kind", "租金", "must_have", None, "active", None),
            ("bad-importance", "租金", "hard", 4, "active", None),
            ("bad-status", "租金", "hard", None, "archived", None),
            ("bad-deleted", "租金", "hard", None, "deleted", None),
        ]
        for name, dim, kind, importance, status, deleted_at in bad_rows:
            with pytest.raises(Exception):
                db.execute(
                    text(
                        """
                        INSERT INTO requirements
                          (plan_id, name, dimension, constraint_type, importance, status, deleted_at)
                        VALUES
                          (:plan, :name, :dim, :kind, :importance, :status, :deleted)
                        """
                    ),
                    {
                        "plan": plan.id,
                        "name": name,
                        "dim": dim,
                        "kind": kind,
                        "importance": importance,
                        "status": status,
                        "deleted": deleted_at,
                    },
                )
            db.rollback()


def test_value_number_uses_four_decimal_precision():
    """Numeric(14,4): HALF_UP to 4 places, no silent truncation."""
    assert str(repo.quantize_value_number(4500.12345)) == "4500.1235"
    assert str(repo.quantize_value_number("0.00004")) == "0.0000"
    assert str(repo.quantize_value_number("9999999999.9999")) == "9999999999.9999"
    assert str(repo.quantize_value_number("-9999999999.9999")) == "-9999999999.9999"
    for value in (
        "10000000000",
        "-10000000000",
        "1e100",
        "12345678901",
        "9999999999.99995",
        "-9999999999.99995",
        float("nan"),
        float("inf"),
        float("-inf"),
    ):
        with pytest.raises(repo.ValueNumberError):
            repo.quantize_value_number(value)
