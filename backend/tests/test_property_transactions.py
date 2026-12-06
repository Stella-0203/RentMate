"""M03 layer-2 transaction tests against the real database."""

import pytest
from sqlalchemy import text

from app.modules.archive.models import Material, MaterialLink
from app.modules.planning.schemas import PlanCreate
from app.modules.property import service
from app.modules.property.schemas import PropertyCreate, PropertyStatus, PropertyUpdate
from tests import _m02m03_support as support


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _setup(db, user, with_material=False, with_items=0):
    support.provision_user(user)
    from app.modules.planning import service as planning_service

    created = planning_service.create_plan(
        db, user.id, PlanCreate(name="m02m03-plan", city=None, area=None, note=None)
    )
    plan = service.get_owned_plan(db, created.id, user.id)
    prop = service.create_property(
        db, plan,
        PropertyCreate(name="m02m03-房源", source_channel="中介", source_url=None, note=None),
    )
    if with_material:
        material = Material(
            plan_id=plan.id,
            title="m02m03-材料",
            material_type="text",
            origin="upload",
            content_text="一段文本",
            uploaded_by=user.id,
        )
        db.add(material)
        db.flush()
        db.add(
            MaterialLink(
                material_id=material.id,
                target_type="property",
                target_id=prop.id,
                linked_by=user.id,
            )
        )
        db.flush()
        for i in range(with_items):
            db.execute(
                text(
                    """
                    INSERT INTO information_items
                      (property_id, name, category, nature, confirm_status, status_before_exclusion)
                    VALUES (:pid, :name, 'fact', 'assertion', :status, :prior)
                    """
                ),
                {
                    "pid": prop.id,
                    "name": f"m02m03-item-{i}",
                    "status": "pending" if i < 2 else "excluded",
                    "prior": "pending" if i >= 2 else None,
                },
            )
    db.commit()
    return plan, prop


def test_four_states_are_independent_and_db_check_holds():
    """TC2-PROP-01: four states do not interfere; invalid values are rejected."""
    user = support.new_user()
    with support.db_session() as db:
        plan, p1 = _setup(db, user)
        p2 = service.create_property(
            db, plan, PropertyCreate(name="m02m03-房源2")
        )
        service.update_property(db, p1, PropertyUpdate(status=PropertyStatus.SIGNED))
        service.update_property(
            db, p2, PropertyUpdate(status=PropertyStatus.CONSIDERING)
        )
        assert p1.status == "signed" and p2.status == "considering"
        db.commit()
        with pytest.raises(Exception):
            db.execute(
                text(
                    "UPDATE properties SET status = 'rented' WHERE id = :id"
                ),
                {"id": p1.id},
            )
        db.rollback()


def test_defaults_and_timestamps():
    """TC2-PROP-02: default status, timestamps, nullable columns."""
    user = support.new_user()
    with support.db_session() as db:
        plan, prop = _setup(db, user)
        assert prop.status == "to_learn"
        assert prop.created_at is not None and prop.updated_at is not None
        assert prop.source_link is None and prop.note is None
        db.commit()


def test_derived_counts_are_real_queries():
    """material_count / pending_item_count come from the actual tables."""
    user = support.new_user()
    with support.db_session() as db:
        plan, prop = _setup(db, user, with_material=True, with_items=3)
        material_count, pending_count, open_issues = service.derived_counts(db, prop)
        assert material_count == 1
        assert pending_count == 2
        assert open_issues == 0  # TODO(M09): issues table does not exist yet
        db.commit()


def test_material_count_excludes_tombstoned_material_with_stale_active_link():
    """W3-C D-W3C-01/D-W3C-04: the M04 count joins Material and filters tombstones."""
    user = support.new_user()
    with support.db_session() as db:
        _plan, prop = _setup(db, user, with_material=True)
        db.execute(
            text(
                """
                UPDATE materials
                SET deleted_at = now(), content_deleted_at = now(),
                    content_text = NULL, parsed_text = NULL, storage_key = NULL
                WHERE plan_id = :plan_id
                """
            ),
            {"plan_id": prop.plan_id},
        )
        db.commit()
        material_count, pending_count, _open_issues = service.derived_counts(db, prop)
        assert material_count == 0
        assert pending_count == 0
