"""M10-A service tests: defaults, dimensions, properties and ownership."""

import uuid

import pytest
from sqlalchemy import event, text

from app.modules.comparison import service
from app.modules.comparison.schemas import (
    ComparisonDimensionInput,
    ComparisonPlanCreate,
    ComparisonPropertyAdd,
)
from app.modules.planning.models import RentalPlan
from app.shared.errors import AppError
from tests import _m10_support as support


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _seed_plan(tmp_path, user, *, name_suffix: str = "svc") -> str:
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        created = client.post(
            "/api/v1/plans",
            json={
                "name": f"{support.PLAN_PREFIX}{name_suffix}-{uuid.uuid4().hex[:8]}",
                "city": "上海",
                "area": "徐汇",
                "note": None,
            },
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert created.status_code == 201, created.text
        return created.json()["id"]


def _add_property(tmp_path, user, plan_id: str, name: str = "房源") -> str:
    with support.api_client(tmp_path, user) as client:
        created = client.post(
            f"/api/v1/plans/{plan_id}/properties",
            json={"name": name},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert created.status_code == 201, created.text
        return created.json()["id"]


def _dimension(name: str, item_code: str | None, source: str = "custom") -> ComparisonDimensionInput:
    return ComparisonDimensionInput(
        name=name,
        item_code=item_code,
        note=None,
        source=source,
        sort_order=1,
    )


def test_create_writes_two_default_dimensions_and_properties(tmp_path):
    user = support.new_user()
    plan_id = _seed_plan(tmp_path, user)
    first = _add_property(tmp_path, user, plan_id, "默认房源甲")
    second = _add_property(tmp_path, user, plan_id, "默认房源乙")

    with support.db_session() as db:
        created = service.create_plan(
            db,
            user,
            uuid.UUID(plan_id),
            ComparisonPlanCreate(
                name="m10-api-默认维度",
                property_ids=[uuid.UUID(first), uuid.UUID(second)],
            ),
        )
        db.commit()

        assert [(d.name, d.item_code, d.source, d.sort_order) for d in created.dimensions] == [
            ("租金", "rent_monthly", "default", 1),
            ("押金", "deposit_amount", "default", 2),
        ]
        assert set(created.property_ids) == {uuid.UUID(first), uuid.UUID(second)}


def test_create_rejects_duplicate_cross_plan_and_foreign_plan(tmp_path):
    owner = support.new_user()
    other = support.new_user()
    plan_a = _seed_plan(tmp_path, owner, name_suffix="a")
    property_a = _add_property(tmp_path, owner, plan_a, "A")
    plan_b = _seed_plan(tmp_path, owner, name_suffix="b")
    property_b = _add_property(tmp_path, owner, plan_b, "B")
    other_plan = _seed_plan(tmp_path, other, name_suffix="other")

    with support.db_session() as db:
        with pytest.raises(AppError) as duplicate:
            service.create_plan(
                db,
                owner,
                uuid.UUID(plan_a),
                ComparisonPlanCreate(
                    name="dup",
                    property_ids=[uuid.UUID(property_a), uuid.UUID(property_a)],
                ),
            )
        assert duplicate.value.code == "VALIDATION_FAILED"
        assert duplicate.value.details[0]["field"] == "property_ids"

        with pytest.raises(AppError) as cross_plan:
            service.create_plan(
                db,
                owner,
                uuid.UUID(plan_a),
                ComparisonPlanCreate(
                    name="cross",
                    property_ids=[uuid.UUID(property_a), uuid.UUID(property_b)],
                ),
            )
        assert cross_plan.value.code == "VALIDATION_FAILED"
        assert cross_plan.value.details[0]["issue"] == "cross_plan"

        with pytest.raises(AppError) as foreign:
            service.create_plan(
                db,
                owner,
                uuid.UUID(other_plan),
                ComparisonPlanCreate(name="foreign"),
            )
        assert foreign.value.code == "OVERREACH"
        assert foreign.value.http_status == 404


def test_list_and_get_are_owner_scoped(tmp_path):
    owner = support.new_user()
    stranger = support.new_user()
    support.provision_user(stranger)
    plan_id = _seed_plan(tmp_path, owner)

    with support.db_session() as db:
        first = service.create_plan(
            db, owner, uuid.UUID(plan_id), ComparisonPlanCreate(name="first")
        )
        second = service.create_plan(
            db, owner, uuid.UUID(plan_id), ComparisonPlanCreate(name="second")
        )
        db.commit()

        listed = service.list_plans(db, owner, uuid.UUID(plan_id))
        assert {item.id for item in listed} == {first.id, second.id}
        assert service.get_plan(db, owner, first.id).id == first.id

        with pytest.raises(AppError) as list_foreign:
            service.list_plans(db, stranger, uuid.UUID(plan_id))
        assert list_foreign.value.code == "OVERREACH"

        with pytest.raises(AppError) as get_foreign:
            service.get_plan(db, stranger, first.id)
        assert get_foreign.value.code == "OVERREACH"


def test_replace_dimensions_normalizes_and_bumps_only_on_change(tmp_path):
    user = support.new_user()
    plan_id = _seed_plan(tmp_path, user)

    with support.db_session() as db:
        created = service.create_plan(
            db, user, uuid.UUID(plan_id), ComparisonPlanCreate(name="dims")
        )
        db.commit()
        row = db.get(RentalPlan, uuid.UUID(plan_id))
        assert row is not None

        unchanged = [
            _dimension("租金", "rent_monthly", "default"),
            _dimension("押金", "deposit_amount", "default"),
        ]
        before = db.execute(
            text("SELECT updated_at FROM comparison_plans WHERE id = :cid"),
            {"cid": created.id},
        ).scalar_one()
        service.replace_dimensions(db, user, created.id, unchanged)
        db.commit()
        after_same = db.execute(
            text("SELECT updated_at FROM comparison_plans WHERE id = :cid"),
            {"cid": created.id},
        ).scalar_one()
        assert after_same == before

        replacement = [
            _dimension("押金", "deposit_amount", "default"),
            _dimension("楼层", None),
        ]
        updated = service.replace_dimensions(db, user, created.id, replacement)
        db.commit()
        assert [(d.name, d.item_code, d.source, d.sort_order) for d in updated.dimensions] == [
            ("押金", "deposit_amount", "default", 1),
            ("楼层", None, "custom", 2),
        ]
        after_change = db.execute(
            text("SELECT updated_at FROM comparison_plans WHERE id = :cid"),
            {"cid": created.id},
        ).scalar_one()
        assert after_change > before

        assert service.replace_dimensions(db, user, created.id, replacement).dimensions == updated.dimensions

        with pytest.raises(AppError) as mismatch:
            service.replace_dimensions(
                db,
                user,
                created.id,
                [_dimension("租金", "rent_amount", "default")],
            )
        assert mismatch.value.code == "VALIDATION_FAILED"
        assert mismatch.value.details[0]["field"] == "source"

        with pytest.raises(AppError) as duplicate:
            service.replace_dimensions(
                db,
                user,
                created.id,
                [_dimension("楼层", None), _dimension("楼层", None)],
            )
        assert duplicate.value.code == "VALIDATION_FAILED"
        assert duplicate.value.details[0]["issue"] == "duplicate"

        with pytest.raises(AppError) as blank:
            service.replace_dimensions(
                db, user, created.id, [_dimension("   ", None)]
            )
        assert blank.value.code == "VALIDATION_FAILED"

        empty = service.replace_dimensions(db, user, created.id, [])
        db.commit()
        assert empty.dimensions == []


def test_add_and_remove_property_rules(tmp_path):
    owner = support.new_user()
    other = support.new_user()
    plan_a = _seed_plan(tmp_path, owner, name_suffix="a")
    plan_b = _seed_plan(tmp_path, owner, name_suffix="b")
    property_a = _add_property(tmp_path, owner, plan_a, "A")
    property_b = _add_property(tmp_path, owner, plan_b, "B")
    other_plan = _seed_plan(tmp_path, other, name_suffix="other")
    other_property = _add_property(tmp_path, other, other_plan, "他人房源")

    with support.db_session() as db:
        created = service.create_plan(
            db, owner, uuid.UUID(plan_a), ComparisonPlanCreate(name="props")
        )
        db.commit()

        added = service.add_property(
            db, owner, created.id, ComparisonPropertyAdd(property_id=uuid.UUID(property_a))
        )
        db.commit()
        assert added.property_ids == [uuid.UUID(property_a)]

        with pytest.raises(AppError) as duplicate:
            service.add_property(
                db, owner, created.id, ComparisonPropertyAdd(property_id=uuid.UUID(property_a))
            )
        assert duplicate.value.code == "VALIDATION_FAILED"
        assert duplicate.value.details[0]["issue"] == "duplicate"

        with pytest.raises(AppError) as cross_plan:
            service.add_property(
                db, owner, created.id, ComparisonPropertyAdd(property_id=uuid.UUID(property_b))
            )
        assert cross_plan.value.code == "VALIDATION_FAILED"
        assert cross_plan.value.details[0]["issue"] == "cross_plan"

        with pytest.raises(AppError) as foreign:
            service.add_property(
                db,
                owner,
                created.id,
                ComparisonPropertyAdd(property_id=uuid.UUID(other_property)),
            )
        assert foreign.value.code == "OVERREACH"

        with pytest.raises(AppError) as missing:
            service.add_property(
                db,
                owner,
                created.id,
                ComparisonPropertyAdd(property_id=uuid.uuid4()),
            )
        assert missing.value.code == "OVERREACH"

        service.remove_property(db, owner, created.id, uuid.UUID(property_a))
        db.commit()
        assert service.get_plan(db, owner, created.id).property_ids == []

        with pytest.raises(AppError) as gone:
            service.remove_property(db, owner, created.id, uuid.UUID(property_a))
        assert gone.value.code == "OVERREACH"


def test_row_lock_timeout_maps_to_409(tmp_path):
    user = support.new_user()
    plan_id = _seed_plan(tmp_path, user, name_suffix="row-lock")
    first = _add_property(tmp_path, user, plan_id, "锁房源甲")
    second = _add_property(tmp_path, user, plan_id, "锁房源乙")
    with support.db_session() as setup:
        created = service.create_plan(
            setup,
            user,
            uuid.UUID(plan_id),
            ComparisonPlanCreate(
                name="row-lock",
                property_ids=[uuid.UUID(first), uuid.UUID(second)],
            ),
        )
        setup.commit()
        comparison_id = created.id

    with support.db_session() as holder, support.db_session() as writer:
        holder.execute(
            text("SELECT id FROM comparison_plans WHERE id=:id FOR UPDATE"),
            {"id": comparison_id},
        )
        with pytest.raises(AppError) as locked:
            service.replace_dimensions(
                writer,
                user,
                comparison_id,
                [_dimension("楼层", None)],
            )
        assert locked.value.code == "STATE_ILLEGAL"
        assert locked.value.http_status == 409
        writer.rollback()
        holder.rollback()


def test_list_plans_batches_dimensions_and_properties(tmp_path):
    """W3-C D-W3C-03: CMP-01 uses one child query per dataset, not per plan."""
    user = support.new_user()
    plan_id = _seed_plan(tmp_path, user)
    with support.api_client(tmp_path, user) as client:
        for index in range(3):
            support.create_comparison(client, plan_id, name=f"批量方案-{index}")

    with support.db_session() as db:
        statements: list[str] = []

        def record(_conn, _cursor, statement, _parameters, _context, _executemany):
            statements.append(statement)

        bind = db.get_bind()
        event.listen(bind, "before_cursor_execute", record)
        try:
            plans = service.list_plans(db, user, uuid.UUID(plan_id))
        finally:
            event.remove(bind, "before_cursor_execute", record)

    assert len(plans) == 3
    assert all(len(plan.dimensions) == 2 for plan in plans)
    selects = [
        statement
        for statement in statements
        if statement.lstrip().upper().startswith("SELECT")
    ]
    # plan ownership, plans, dimensions batch, properties batch.
    assert len(selects) <= 4


def test_build_context_uses_public_queries(tmp_path):
    user = support.new_user()
    plan_id = _seed_plan(tmp_path, user)
    property_id = _add_property(tmp_path, user, plan_id, "上下文房源")

    with support.api_client(tmp_path, user) as client:
        requirement = client.post(
            f"/api/v1/plans/{plan_id}/requirements",
            json={"name": "预算", "kind": "hard", "dimension": "租金"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert requirement.status_code == 201, requirement.text
        comparison = client.post(
            f"/api/v1/plans/{plan_id}/comparisons",
            json={"name": "上下文", "property_ids": [property_id]},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert comparison.status_code == 201, comparison.text

    with support.db_session() as db:
        context = service.build_context(db, user, uuid.UUID(comparison.json()["id"]))
        assert [requirement.name for requirement in context.requirements] == ["预算"]
        assert [item.id for item in context.properties] == [uuid.UUID(property_id)]
        assert context.effective_values == ()
        assert context.open_issue_counts[uuid.UUID(property_id)] == 0


def test_concurrent_dimension_write_times_out_with_409(tmp_path):
    user = support.new_user()
    plan_id = _seed_plan(tmp_path, user)

    with support.db_session() as setup:
        created = service.create_plan(
            setup, user, uuid.UUID(plan_id), ComparisonPlanCreate(name="lock")
        )
        setup.commit()
        comparison_id = created.id

    with support.db_session() as holder, support.db_session() as writer:
        holder.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": f"comparison:{comparison_id}"},
        )
        with pytest.raises(AppError) as locked:
            service.replace_dimensions(
                writer,
                user,
                comparison_id,
                [_dimension("楼层", None)],
            )
        assert locked.value.code == "STATE_ILLEGAL"
        assert locked.value.http_status == 409
        writer.rollback()
        holder.rollback()

