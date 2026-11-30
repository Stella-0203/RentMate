"""M02 layer-2 transaction tests against the real database.

Each test provisions its own users/plans, calls the orchestration layer
directly (no HTTP), and cleans up so the suite stays repeatable.
"""

import uuid

import pytest
from sqlalchemy import text

from app.modules.planning import repo, service
from app.modules.planning.schemas import (
    PlanCreate,
    RequirementCreate,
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


def _plan(db, user, name="m02m03-plan"):
    support.provision_user(user)
    return service.create_plan(
        db,
        user.id,
        PlanCreate(name=name, city="上海", area="徐汇", note=None),
    )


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

        # Repeat DELETE answers 404.
        with pytest.raises(AppError) as exc:
            service.delete_requirement(db, stored)
        assert exc.value.code == "NOT_FOUND"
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
    with pytest.raises(repo.ValueNumberError):
        repo.quantize_value_number("12345678901")
