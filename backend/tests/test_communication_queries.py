"""M06 read-only CommunicationQuery tests on the real communication tables."""

import os
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import text as sql_text

from app.db.session import create_db_engine, create_session_factory
from app.modules.agent.commitments import M06CommunicationSource
from app.modules.communication import repo, service
from app.modules.communication.queries import CommunicationQuery
from app.modules.communication.schemas import CommunicationCreate, VersionCreate
from app.modules.planning import service as planning_service
from app.modules.planning.schemas import PlanCreate
from app.modules.property import service as property_service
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


def _seed(db, user):
    support.provision_user(user)
    plan = planning_service.create_plan(db, user.id, PlanCreate(name="m06m09-plan"))
    prop = property_service.create_property(
        db,
        plan,
        PropertyCreate(name="m06m09-房源", source_channel=None, source_url=None, note=None),
    )
    record = service.create_communication(
        db,
        user.id,
        prop.id,
        CommunicationCreate(
            occurred_at=datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc),
            content="v1",
        ),
        enqueue_port=lambda *_args, **_kwargs: None,
    )
    v1 = repo.current_version(db, record.id)
    v2 = service.append_version(
        db,
        user.id,
        record.id,
        VersionCreate(content="v2"),
        enqueue_port=lambda *_args, **_kwargs: None,
    )
    assert v1 is not None
    db.commit()
    return record, v1, v2


def test_get_version_returns_historical_version_and_ownership_fields() -> None:
    user = support.new_user()
    with support.db_session() as db:
        record, v1, _v2 = _seed(db, user)
        view = CommunicationQuery.get_version(db, user.id, v1.id)
        assert view.id == v1.id
        assert view.record_id == record.id
        assert view.property_id == record.property_id
        assert view.version_no == 1
        assert view.content == "v1"
        assert view.created_at == v1.created_at


def test_get_version_reads_each_version_independently() -> None:
    user = support.new_user()
    with support.db_session() as db:
        record, v1, v2 = _seed(db, user)
        first = CommunicationQuery.get_version(db, user.id, v1.id, record_id=record.id)
        second = CommunicationQuery.get_version(db, user.id, v2.id, record_id=record.id)
        assert (first.version_no, first.content) == (1, "v1")
        assert (second.version_no, second.content) == (2, "v2")


def test_missing_version_is_overreach() -> None:
    user = support.new_user()
    with support.db_session() as db:
        support.provision_user(user)
        with pytest.raises(AppError) as error:
            CommunicationQuery.get_version(db, user.id, uuid.uuid4())
        assert error.value.code == "OVERREACH"


def test_other_users_version_is_overreach() -> None:
    owner = support.new_user()
    stranger = support.new_user()
    with support.db_session() as db:
        _record, v1, _v2 = _seed(db, owner)
        support.provision_user(stranger)
        with pytest.raises(AppError) as error:
            CommunicationQuery.get_version(db, stranger.id, v1.id)
        assert error.value.code == "OVERREACH"


def test_record_id_mismatch_is_overreach() -> None:
    user = support.new_user()
    with support.db_session() as db:
        _record, v1, _v2 = _seed(db, user)
        with pytest.raises(AppError) as error:
            CommunicationQuery.get_version(db, user.id, v1.id, record_id=uuid.uuid4())
        assert error.value.code == "OVERREACH"


def test_record_id_can_be_omitted_for_owner_lookup() -> None:
    user = support.new_user()
    with support.db_session() as db:
        _record, v1, _v2 = _seed(db, user)
        view = CommunicationQuery.get_version(db, user.id, v1.id)
        assert view.id == v1.id


def test_m06_source_reads_historical_version_and_rejects_other_user() -> None:
    user = support.new_user()
    with support.db_session() as db:
        record, v1, _v2 = _seed(db, user)
        db.execute(
            sql_text(
                "INSERT INTO information_items "
                "(id,property_id,name,category,nature,value_text,confirm_status) "
                "VALUES (:id,:pid,'租金','cost','fact','9000','pending')"
            ),
            {"id": uuid.uuid4(), "pid": record.property_id},
        )
        db.commit()
        v1_id = v1.id
    engine = create_db_engine(os.environ["DATABASE_URL"])
    factory = create_session_factory(engine)
    try:
        source = M06CommunicationSource(factory)
        context = source.load(user.id, v1_id)
        assert context is not None
        assert context.version_text == "v1"
        assert context.locators == ()
        assert len(context.value_summaries) == 1
        assert context.value_summaries[0].name == "租金"
        assert "9000" in context.value_summaries[0].summary
        assert source.load(uuid.uuid4(), v1_id) is None
    finally:
        engine.dispose()
