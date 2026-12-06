"""M06 layer-2 transaction tests against the REAL 0007 communication tables.

communication_records / communication_versions come from the 0007 migration
(append-only trigger + CHECKs + source_assertions FK). Tests call the
orchestration layer directly; the M06-only support module provides DB/session
helpers and cleanup.
"""

import uuid

import pytest
from sqlalchemy import select, text

from app.modules.agent.models import AgentJob
from app.modules.communication import repo, service
from app.modules.communication.schemas import CommunicationCreate, VersionCreate
from app.modules.property import service as property_service
from app.modules.planning import service as planning_service
from app.modules.planning.schemas import PlanCreate
from app.modules.property.schemas import PropertyCreate
from app.shared.errors import AppError
from tests import _m06_support as support


@pytest.fixture(scope="module", autouse=True)
def _tables():
    support.verify_m06_tables()
    yield


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _fixture(db, user):
    support.provision_user(user)
    plan = planning_service.create_plan(
        db, user.id, PlanCreate(name="m06m09-plan")
    )
    prop = property_service.create_property(
        db,
        plan,
        PropertyCreate(name="m06m09-房源", source_channel=None, source_url=None, note=None),
    )
    return plan, prop


def test_create_record_enqueues_v1_only(monkeypatch):
    user = support.new_user()
    calls = []

    def fake_enqueue(db, **kwargs):
        calls.append(kwargs)

    with support.db_session() as db:
        _plan, prop = _fixture(db, user)
        record = service.create_communication(
            db,
            user.id,
            prop.id,
            CommunicationCreate(
                occurred_at="2026-11-29T10:00:00+00:00",
                counterparty="房东",
                channel="wechat",
                content="租金4500",
            ),
            enqueue_port=fake_enqueue,
        )
        versions = repo.list_versions(db, record.id)
        assert len(versions) == 1
        assert versions[0].version_no == 1
        assert versions[0].change_type == "create"
        assert record.current_version_no == 1
        assert len(calls) == 1
        assert calls[0]["task_type"] == "extract_commitments"
        assert calls[0]["target_type"] == "communication_version"
        assert calls[0]["target_id"] == versions[0].id
        assert calls[0]["enqueue_key"] == service.extract_commitments_enqueue_key(versions[0].id)
        assert calls[0]["payload"] == {"communication_version_id": str(versions[0].id)}
        db.commit()


def test_append_version_is_immutable_and_enqueues():
    user = support.new_user()
    calls = []

    def fake_enqueue(db, **kwargs):
        calls.append(kwargs)

    with support.db_session() as db:
        _plan, prop = _fixture(db, user)
        record = service.create_communication(
            db,
            user.id,
            prop.id,
            CommunicationCreate(
                occurred_at="2026-11-29T10:00:00+00:00",
                content="v1",
            ),
            enqueue_port=fake_enqueue,
        )
        v1_id = repo.current_version(db, record.id).id
        v2 = service.append_version(
            db, user.id, record.id, VersionCreate(content="v2"), enqueue_port=fake_enqueue
        )
        assert v2.version_no == 2
        assert record.current_version_no == 2
        assert [row.version_no for row in repo.list_versions(db, record.id)] == [1, 2]
        assert len(calls) == 2
        assert calls[1]["target_id"] == v2.id
        # old version untouched
        db.flush()
        assert db.get(type(v2), v1_id).content == "v1"
        db.commit()


def test_append_refreshes_a_preloaded_record_before_assigning_version():
    user = support.new_user()
    with support.db_session() as first, support.db_session() as second:
        _plan, prop = _fixture(first, user)
        record = service.create_communication(
            first,
            user.id,
            prop.id,
            CommunicationCreate(occurred_at="2026-11-29T10:00:00+00:00", content="v1"),
            enqueue_port=lambda *_args, **_kwargs: None,
        )
        first.commit()
        preloaded = repo.get_owned_record(second, record.id, user.id)
        assert preloaded is not None and preloaded.current_version_no == 1

        service.append_version(
            first,
            user.id,
            record.id,
            VersionCreate(content="v2"),
            enqueue_port=lambda *_args, **_kwargs: None,
        )
        first.commit()

        third = service.append_version(
            second,
            user.id,
            record.id,
            VersionCreate(content="v3"),
            enqueue_port=lambda *_args, **_kwargs: None,
        )
        second.commit()
        assert third.version_no == 3
        assert [row.version_no for row in repo.list_versions(second, record.id)] == [1, 2, 3]


def test_cross_user_record_is_overreach():
    user = support.new_user()
    other = support.new_user()
    with support.db_session() as db:
        _plan, prop = _fixture(db, user)
        record = service.create_communication(
            db,
            user.id,
            prop.id,
            CommunicationCreate(occurred_at="2026-11-29T10:00:00+00:00", content="x"),
        )
        db.commit()
    with support.db_session() as db:
        with pytest.raises(AppError) as exc:
            service.get_communication(db, record.id, other.id)
        assert exc.value.code == "OVERREACH"


def test_attachment_must_belong_to_same_plan():
    user = support.new_user()
    with support.db_session() as db:
        plan, prop = _fixture(db, user)
        from app.modules.archive.models import Material

        good = Material(
            plan_id=plan.id,
            title="同计划材料",
            material_type="text",
            origin="communication",
            content_text="内容",
            uploaded_by=user.id,
        )
        other_plan = planning_service.create_plan(
            db, user.id, PlanCreate(name="m06m09-plan-2")
        )
        bad = Material(
            plan_id=other_plan.id,
            title="别处材料",
            material_type="text",
            origin="communication",
            content_text="内容",
            uploaded_by=user.id,
        )
        db.add_all([good, bad])
        db.flush()

        record = service.create_communication(
            db,
            user.id,
            prop.id,
            CommunicationCreate(
                occurred_at="2026-11-29T10:00:00+00:00",
                content="带附件",
                attachment_material_ids=[good.id],
            ),
        )
        assert repo.active_attachment_ids(db, record.id) == {good.id}
        assert len(repo.list_attachments(db, record.id)) == 1

        with pytest.raises(AppError) as exc:
            service.create_communication(
                db,
                user.id,
                prop.id,
                CommunicationCreate(
                    occurred_at="2026-11-29T10:00:00+00:00",
                    content="跨计划附件",
                    attachment_material_ids=[bad.id],
                ),
            )
        # M06 spec §8: 附件材料跨计划 → 422 (VALIDATION_FAILED), not 404.
        assert exc.value.code == "VALIDATION_FAILED"
        db.commit()


def test_enqueue_payload_key_is_stable():
    version_id = uuid.uuid4()
    key = service.extract_commitments_enqueue_key(version_id)
    assert key == f"extract_commitments:communication_version:{version_id}"
    assert service.EXTRACT_COMMITMENTS_TASK_TYPE in key


def test_real_0007_table_enforces_append_only_and_checks():
    """The 0007 migration's trigger/CHECKs must hold on the real table."""
    from sqlalchemy.exc import DBAPIError, IntegrityError

    user = support.new_user()
    with support.db_session() as db:
        _plan, prop = _fixture(db, user)
        record = service.create_communication(
            db,
            user.id,
            prop.id,
            CommunicationCreate(
                occurred_at="2026-11-29T10:00:00+00:00", content="真实表"
            ),
            enqueue_port=lambda *_a, **_k: None,
        )
        version = repo.current_version(db, record.id)
        db.commit()

    # UPDATE / DELETE on a version row are refused by the append-only trigger.
    # The trigger raises at statement execution time, not at COMMIT.
    for operation in (
        "UPDATE communication_versions SET content='篡改' WHERE id=:v",
        "DELETE FROM communication_versions WHERE id=:v",
    ):
        with support.db_session() as db:
            with pytest.raises((DBAPIError, IntegrityError)):
                db.execute(text(operation), {"v": version.id})
            db.rollback()

    # CHECK(version_no >= 1) and UNIQUE(record_id, version_no) are real.
    with support.db_session() as db:
        with pytest.raises(IntegrityError):
            db.execute(
                text(
                    "INSERT INTO communication_versions "
                    "(record_id, version_no, content, change_type, created_by) "
                    "VALUES (:r, 0, 'bad', 'append', :u)"
                ),
                {"r": record.id, "u": user.id},
            )
            db.flush()
        db.rollback()
        with pytest.raises(IntegrityError):
            db.execute(
                text(
                    "INSERT INTO communication_versions "
                    "(record_id, version_no, content, change_type, created_by) "
                    "VALUES (:r, 1, 'dup', 'append', :u)"
                ),
                {"r": record.id, "u": user.id},
            )
            db.flush()
        db.rollback()
