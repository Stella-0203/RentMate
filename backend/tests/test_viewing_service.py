"""Viewing record service.

The viewing tables are not migrated yet. Tests create them in a throwaway schema
on one connection, then drop that schema. ``public`` is not altered.
"""

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import create_db_engine
from app.modules.identity.models import User
from app.modules.identity.passwords import hash_password
from app.modules.identity.schemas import CurrentUser
from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property
from app.modules.viewing.models import ViewingObservation, ViewingRecord
from app.modules.viewing.schemas import ChecklistItem, ViewingUpdate
from app.modules.viewing.service import ChecklistSnapshot, create_viewing, get_viewing, list_viewings, update_viewing
from app.shared.errors import AppError

_PASSWORD = "demo12345"
_EMAIL_PREFIX = "m05b-"
_TABLES = """
CREATE TABLE viewing_records (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    property_id uuid NOT NULL REFERENCES public.properties(id) ON DELETE RESTRICT,
    viewed_at timestamptz NOT NULL,
    remark text,
    checklist jsonb NOT NULL DEFAULT '[]'::jsonb,
    checklist_generated_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_viewing_records_checklist CHECK (jsonb_typeof(checklist) = 'array')
);
CREATE INDEX ix_viewing_records_property_id_viewed_at
    ON viewing_records (property_id, viewed_at DESC);
CREATE TABLE viewing_observations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    viewing_record_id uuid NOT NULL REFERENCES viewing_records(id) ON DELETE CASCADE,
    content text NOT NULL,
    observed_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_viewing_observations_viewing_record_id_observed_at
    ON viewing_observations (viewing_record_id, observed_at);
"""


@pytest.fixture
def db() -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(os.environ["DATABASE_URL"])
    connection = engine.connect()
    schema = f"m05b_{uuid.uuid4().hex}"
    factory = sessionmaker(bind=connection, autoflush=False, autocommit=False, expire_on_commit=False)
    connection.execute(text(f"CREATE SCHEMA {schema}"))
    connection.execute(text(f"SET search_path TO {schema}, public"))
    connection.execute(text(_TABLES))
    connection.commit()
    try:
        yield factory
    finally:
        try:
            _purge(factory)
        finally:
            connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            connection.commit()
            public_records = connection.execute(text("SELECT to_regclass('public.viewing_records')")).scalar()
            public_observations = connection.execute(
                text("SELECT to_regclass('public.viewing_observations')")
            ).scalar()
            assert public_records is not None
            assert public_observations is not None
            connection.close()
            engine.dispose()


def test_owner_lists_records_in_viewed_at_order_without_rewriting_them(db: sessionmaker[Session]) -> None:
    user_id, _plan_id, property_id = _seed(db)
    actor = _actor(user_id)
    earlier = _moment(1)
    later = _moment(3)
    with _tx(db) as session:
        first = create_viewing(session, actor, property_id, earlier, "早", _snapshot(_moment(2)))
        second = create_viewing(session, actor, property_id, later, "晚", _snapshot(_moment(4), text="第二份"))
        _observation(session, first.id, "窗边有潮渍", _moment(5))
    with _tx(db) as session:
        listed = list_viewings(session, actor, property_id)
        assert [row.id for row in listed] == [second.id, first.id]
        assert listed[1].checklist[0].text == "核对租金"
        assert listed[1].observations[0].content == "窗边有潮渍"
        stored = _observation_rows(session, first.id)
        assert stored == [("窗边有潮渍",)]


def test_other_user_and_missing_property_are_rejected(db: sessionmaker[Session]) -> None:
    user_id, _plan_id, property_id = _seed(db)
    other_id, _other_plan, _other_property = _seed(db)
    owner = _actor(user_id)
    stranger = _actor(other_id)
    with _tx(db) as session:
        created = create_viewing(session, owner, property_id, _moment(1), None, _snapshot(_moment(2)))
    with _tx(db) as session:
        with pytest.raises(AppError) as listed:
            list_viewings(session, stranger, property_id)
        assert listed.value.code == "OVERREACH"
        with pytest.raises(AppError) as missing_property:
            list_viewings(session, owner, uuid.uuid4())
        assert missing_property.value.code == "NOT_FOUND"
        with pytest.raises(AppError) as missing_record:
            get_viewing(session, owner, uuid.uuid4())
        assert missing_record.value.code == "NOT_FOUND"
        with pytest.raises(AppError) as hidden:
            get_viewing(session, stranger, created.id)
        assert hidden.value.code == "OVERREACH"
        with pytest.raises(AppError) as hidden_update:
            update_viewing(session, stranger, created.id, ViewingUpdate.model_validate({"remark": "越权"}))
        assert hidden_update.value.code == "OVERREACH"


def test_same_property_keeps_multiple_checklist_snapshots(db: sessionmaker[Session]) -> None:
    user_id, _plan_id, property_id = _seed(db)
    actor = _actor(user_id)
    generated = _moment(8)
    with _tx(db) as session:
        created = create_viewing(
            session,
            actor,
            property_id,
            _moment(9),
            "带清单",
            _snapshot(generated, text="已保存的清单"),
        )
        again = create_viewing(session, actor, property_id, _moment(10), None, _snapshot(_moment(11)))
    with _tx(db) as session:
        detail = get_viewing(session, actor, created.id)
        assert detail.property_id == property_id
        assert detail.remark == "带清单"
        assert detail.checklist[0].text == "已保存的清单"
        assert detail.checklist[0].source_type == "requirement"
        stored = session.get(ViewingRecord, created.id)
        assert stored is not None
        assert stored.checklist_generated_at == generated
        assert get_viewing(session, actor, again.id).id == again.id
        assert len(list_viewings(session, actor, property_id)) == 2


def test_detail_returns_observations_and_later_writes_do_not_change_them(db: sessionmaker[Session]) -> None:
    user_id, _plan_id, property_id = _seed(db)
    actor = _actor(user_id)
    generated = _moment(1)
    with _tx(db) as session:
        created = create_viewing(session, actor, property_id, _moment(2), "原备注", _snapshot(generated))
        _observation(session, created.id, "第一条", _moment(3))
        _observation(session, created.id, "第二条", _moment(4))
    with _tx(db) as session:
        detail = get_viewing(session, actor, created.id)
        assert [row.content for row in detail.observations] == ["第一条", "第二条"]
        listed = list_viewings(session, actor, property_id)
        assert [row.content for row in listed[0].observations] == ["第一条", "第二条"]
        replaced = ChecklistItem(
            id=uuid.uuid4(),
            text="改后的清单",
            source_type="confirmed_item",
            source_ref=uuid.uuid4(),
            checked=True,
            note=None,
            order=1,
        )
        updated = update_viewing(
            session,
            actor,
            created.id,
            ViewingUpdate.model_validate({"remark": "新备注", "checklist": [replaced.model_dump(mode="json")]}),
        )
        assert updated.remark == "新备注"
        assert updated.checklist[0].text == "改后的清单"
        assert [row.content for row in updated.observations] == ["第一条", "第二条"]
        stored = session.get(ViewingRecord, created.id)
        assert stored is not None
        assert stored.property_id == property_id
        assert stored.viewed_at == _moment(2)
        assert stored.checklist_generated_at == generated
        assert _observation_rows(session, created.id) == [("第一条",), ("第二条",)]


def test_omitted_checklist_stays_and_null_checklist_is_rejected(db: sessionmaker[Session]) -> None:
    user_id, _plan_id, property_id = _seed(db)
    actor = _actor(user_id)
    with _tx(db) as session:
        created = create_viewing(session, actor, property_id, _moment(1), "保留", _snapshot(_moment(2), text="原清单"))
        _observation(session, created.id, "不动", _moment(3))
    with _tx(db) as session:
        updated = update_viewing(
            session,
            actor,
            created.id,
            ViewingUpdate.model_validate({"remark": "只改备注"}),
        )
        assert updated.remark == "只改备注"
        assert updated.checklist[0].text == "原清单"
        assert _observation_rows(session, created.id) == [("不动",)]
    with pytest.raises(ValidationError):
        ViewingUpdate.model_validate({"checklist": None})
    with pytest.raises(ValidationError):
        ViewingUpdate.model_validate({"property_id": str(property_id)})
    with pytest.raises(ValidationError):
        ViewingUpdate.model_validate({"viewed_at": _moment(9).isoformat()})
    with pytest.raises(ValidationError):
        ViewingUpdate.model_validate({"checklist_generated_at": _moment(9).isoformat()})


def _snapshot(generated_at: datetime, text: str = "核对租金") -> ChecklistSnapshot:
    return ChecklistSnapshot(
        items=(
            ChecklistItem(
                id=uuid.uuid4(),
                text=text,
                source_type="requirement",
                source_ref=uuid.uuid4(),
                checked=False,
                note=None,
                order=1,
            ),
        ),
        generated_at=generated_at,
    )


def _observation(session: Session, viewing_id: uuid.UUID, content: str, observed_at: datetime) -> None:
    session.add(
        ViewingObservation(
            viewing_record_id=viewing_id,
            content=content,
            observed_at=observed_at,
        )
    )
    session.flush()


def _observation_rows(session: Session, viewing_id: uuid.UUID) -> list[tuple[str]]:
    rows = session.execute(
        text(
            """
            SELECT content
            FROM viewing_observations
            WHERE viewing_record_id = :viewing_id
            ORDER BY observed_at, created_at, id
            """
        ),
        {"viewing_id": viewing_id},
    ).all()
    return [(row.content,) for row in rows]


def _seed(factory: sessionmaker[Session]) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    with _tx(factory) as session:
        user = User(
            email=f"{_EMAIL_PREFIX}{uuid.uuid4().hex}@example.com",
            password_hash=hash_password(_PASSWORD),
            display_name="Stella",
        )
        session.add(user)
        session.flush()
        plan = RentalPlan(user_id=user.id, name="plan")
        session.add(plan)
        session.flush()
        prop = Property(plan_id=plan.id, name="room")
        session.add(prop)
        session.flush()
        return user.id, plan.id, prop.id


def _actor(user_id: uuid.UUID) -> CurrentUser:
    return CurrentUser(
        id=user_id,
        email="m05@example.com",
        display_name="Stella",
        role="user",
        created_at=_moment(0),
    )


def _moment(hour: int) -> datetime:
    return datetime(2026, 11, 30, hour, 0, tzinfo=timezone.utc)


@contextmanager
def _tx(factory: sessionmaker[Session]) -> Iterator[Session]:
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _purge(factory: sessionmaker[Session]) -> None:
    session = factory()
    try:
        session.execute(text("DELETE FROM viewing_observations"))
        session.execute(text("DELETE FROM viewing_records"))
        session.execute(
            text(
                """
                DELETE FROM properties
                WHERE plan_id IN (
                    SELECT id FROM rental_plans
                    WHERE user_id IN (SELECT id FROM users WHERE email LIKE :prefix)
                )
                """
            ),
            {"prefix": f"{_EMAIL_PREFIX}%"},
        )
        session.execute(
            text(
                """
                DELETE FROM rental_plans
                WHERE user_id IN (SELECT id FROM users WHERE email LIKE :prefix)
                """
            ),
            {"prefix": f"{_EMAIL_PREFIX}%"},
        )
        session.execute(
            text("DELETE FROM users WHERE email LIKE :prefix"),
            {"prefix": f"{_EMAIL_PREFIX}%"},
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
