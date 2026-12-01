"""Append-only viewing observations.

Tables live in a throwaway schema on one connection and are dropped afterwards.
Public business tables are not written.
"""

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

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
from app.modules.viewing.schemas import ChecklistItem, ObservationCreate, ObservationDTO
from app.modules.viewing.service import ChecklistSnapshot, add_observation, create_viewing
from app.shared.errors import AppError

_PASSWORD = "demo12345"
_EMAIL_PREFIX = "m05d-"
_TABLES = """
CREATE TABLE users (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email varchar(320) NOT NULL,
    password_hash varchar(255) NOT NULL,
    display_name varchar(80) NOT NULL,
    role varchar(16) NOT NULL DEFAULT 'user',
    status varchar(16) NOT NULL DEFAULT 'active',
    session_version integer NOT NULL DEFAULT 0,
    last_login_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE rental_plans (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id),
    name varchar(120) NOT NULL,
    target_city varchar(80),
    target_area varchar(120),
    expected_start_date date,
    expected_end_date date,
    note text,
    is_demo boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE properties (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    plan_id uuid NOT NULL REFERENCES rental_plans(id),
    name varchar(120) NOT NULL,
    source_link text,
    source_channel varchar(80),
    status varchar(16) NOT NULL DEFAULT 'to_learn',
    note text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE viewing_records (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    property_id uuid NOT NULL REFERENCES properties(id),
    viewed_at timestamptz NOT NULL,
    remark text,
    checklist jsonb NOT NULL DEFAULT '[]'::jsonb,
    checklist_generated_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE viewing_observations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    viewing_record_id uuid NOT NULL REFERENCES viewing_records(id) ON DELETE CASCADE,
    content text NOT NULL,
    observed_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
"""


@pytest.fixture
def db() -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(os.environ["DATABASE_URL"])
    connection = engine.connect()
    schema = f"m05d_{uuid.uuid4().hex}"
    factory = sessionmaker(bind=connection, autoflush=False, autocommit=False, expire_on_commit=False)
    connection.execute(text(f"CREATE SCHEMA {schema}"))
    connection.execute(text(f"SET search_path TO {schema}, public"))
    connection.execute(text(_TABLES))
    connection.commit()
    try:
        yield factory
    finally:
        connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        connection.commit()
        public_records = connection.execute(text("SELECT to_regclass('public.viewing_records')")).scalar()
        public_observations = connection.execute(
            text("SELECT to_regclass('public.viewing_observations')")
        ).scalar()
        public_users = connection.execute(
            text("SELECT count(*) FROM public.users WHERE email LIKE :prefix"),
            {"prefix": f"{_EMAIL_PREFIX}%"},
        ).scalar()
        assert public_records is not None
        assert public_observations is not None
        assert public_users == 0
        connection.close()
        engine.dispose()


def test_owner_appends_observations_without_changing_the_record(db: sessionmaker[Session]) -> None:
    user_id, property_id = _seed(db)
    actor = _actor(user_id)
    with _tx(db) as session:
        created = create_viewing(session, actor, property_id, _moment(1), "原备注", _snapshot())
        stored = session.get(ViewingRecord, created.id)
        assert stored is not None
        before = _record_fields(stored)
        started = datetime.now(timezone.utc)
        first = add_observation(session, actor, created.id, ObservationCreate(content="窗边有潮渍"))
        finished = datetime.now(timezone.utc)
        first_row = session.get(ViewingObservation, first.id)
        assert first_row is not None
        assert first_row.viewing_record_id == created.id
        assert first_row.observed_at.tzinfo is not None
        assert first_row.observed_at.utcoffset() == timedelta(0)
        assert started <= first_row.observed_at <= finished
        assert first_row.created_at is not None and first_row.created_at.tzinfo is not None
        database_now = session.scalar(text("SELECT now()"))
        assert database_now is not None
        assert abs((first_row.created_at - database_now).total_seconds()) < 5
        _assert_dto(first, "窗边有潮渍")
        original = (first_row.id, first_row.content, first_row.observed_at, first_row.created_at)
        second = add_observation(session, actor, created.id, ObservationCreate(content="门锁灵活"))
        session.refresh(first_row)
        session.refresh(stored)
        assert (first_row.id, first_row.content, first_row.observed_at, first_row.created_at) == original
        assert second.id != first.id
        assert second.content == "门锁灵活"
        assert session.get(ViewingObservation, second.id).viewing_record_id == created.id
        assert _record_fields(stored) == before


def test_missing_and_other_users_record_are_rejected(db: sessionmaker[Session]) -> None:
    user_id, property_id = _seed(db)
    stranger_id, _other_property = _seed(db)
    owner = _actor(user_id)
    with _tx(db) as session:
        created = create_viewing(session, owner, property_id, _moment(1), None, _snapshot())
        with pytest.raises(AppError) as missing:
            add_observation(session, owner, uuid.uuid4(), ObservationCreate(content="不存在"))
        assert missing.value.code == "NOT_FOUND"
        with pytest.raises(AppError) as hidden:
            add_observation(session, _actor(stranger_id), created.id, ObservationCreate(content="越权"))
        assert hidden.value.code == "OVERREACH"
        assert session.scalars(text("SELECT id FROM viewing_observations")).all() == []


def test_append_rolls_back_with_the_caller_transaction(db: sessionmaker[Session]) -> None:
    session = db()
    calls = {"commit": 0, "rollback": 0}
    original_commit = session.commit
    original_rollback = session.rollback

    def _commit(*_args: object, **_kwargs: object) -> None:
        calls["commit"] += 1
        raise AssertionError("service committed")

    def _rollback(*_args: object, **_kwargs: object) -> None:
        calls["rollback"] += 1
        raise AssertionError("service rolled back")

    session.commit = _commit  # type: ignore[method-assign]
    session.rollback = _rollback  # type: ignore[method-assign]
    observation_id = uuid.uuid4()
    try:
        user_id, property_id = _user_and_property(session)
        created = create_viewing(session, _actor(user_id), property_id, _moment(1), None, _snapshot())
        added = add_observation(session, _actor(user_id), created.id, ObservationCreate(content="未提交"))
        observation_id = added.id
        assert session.get(ViewingObservation, observation_id) is not None
        assert calls == {"commit": 0, "rollback": 0}
    finally:
        session.commit = original_commit  # type: ignore[method-assign]
        session.rollback = original_rollback  # type: ignore[method-assign]
        session.rollback()
        session.close()
    with _tx(db) as other:
        assert other.get(ViewingObservation, observation_id) is None


def test_content_bounds_follow_the_schema(db: sessionmaker[Session]) -> None:
    user_id, property_id = _seed(db)
    actor = _actor(user_id)
    long_text = "看" * 2000
    with _tx(db) as session:
        created = create_viewing(session, actor, property_id, _moment(1), None, _snapshot())
        empty = add_observation(session, actor, created.id, ObservationCreate(content=""))
        bounded = add_observation(session, actor, created.id, ObservationCreate(content=long_text))
        assert empty.content == ""
        assert session.get(ViewingObservation, empty.id).content == ""
        assert bounded.content == long_text
        assert len(session.get(ViewingObservation, bounded.id).content) == 2000
    with pytest.raises(ValidationError):
        ObservationCreate(content="看" * 2001)
    with pytest.raises(ValidationError):
        ObservationCreate.model_validate({"content": "窗边有潮渍", "observed_at": _moment(2).isoformat()})


def _assert_dto(dto: ObservationDTO, content: str) -> None:
    assert set(type(dto).model_fields) == {"id", "content", "created_at"}
    assert dto.content == content
    dumped = dto.model_dump()
    assert set(dumped) == {"id", "content", "created_at"}
    assert dumped["created_at"].endswith("+08:00")
    assert "observed_at" not in dumped


def _record_fields(row: ViewingRecord) -> tuple[object, ...]:
    return (
        row.property_id,
        row.viewed_at,
        row.remark,
        row.checklist,
        row.checklist_generated_at,
        row.created_at,
        row.updated_at,
    )


def _snapshot() -> ChecklistSnapshot:
    return ChecklistSnapshot(
        items=(
            ChecklistItem(
                id=uuid.uuid4(),
                text="核对租金",
                source_type="requirement",
                source_ref=uuid.uuid4(),
                checked=False,
                note=None,
                order=0,
            ),
        ),
        generated_at=_moment(2),
    )


def _seed(factory: sessionmaker[Session]) -> tuple[uuid.UUID, uuid.UUID]:
    with _tx(factory) as session:
        return _user_and_property(session)


def _user_and_property(session: Session) -> tuple[uuid.UUID, uuid.UUID]:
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
    return user.id, prop.id


def _actor(user_id: uuid.UUID) -> CurrentUser:
    return CurrentUser(
        id=user_id,
        email="m05d@example.com",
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
