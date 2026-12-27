"""Enqueue organize_observation through the existing agent job queue.

Tables live in a throwaway schema and are dropped afterwards.
Public business tables are not written.
"""

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import create_db_engine
from app.modules.agent.jobs import get_handler
from app.modules.identity.models import User
from app.modules.identity.passwords import hash_password
from app.modules.identity.schemas import CurrentUser
from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property
from app.modules.viewing.models import ViewingObservation, ViewingRecord
from app.modules.viewing.schemas import ChecklistItem, ObservationCreate
from app.modules.viewing.service import (
    ChecklistSnapshot,
    add_observation,
    create_viewing,
    enqueue_observation_organization,
)
from app.shared.errors import AppError

_PASSWORD = "demo12345"
_EMAIL_PREFIX = "m05e-"
_SAME_KEY = "m05e-same-key"
_OTHER_KEY = "m05e-other-key"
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
CREATE TABLE agent_jobs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id),
    plan_id uuid,
    task_type varchar(32) NOT NULL,
    target_type varchar(24) NOT NULL,
    target_id uuid NOT NULL,
    status varchar(16) NOT NULL DEFAULT 'queued',
    attempt integer NOT NULL DEFAULT 0,
    max_attempts integer NOT NULL DEFAULT 3,
    next_attempt_at timestamptz,
    lease_expires_at timestamptz,
    worker_id varchar(64),
    last_error text,
    error_code varchar(32),
    payload jsonb NOT NULL,
    result_json jsonb,
    authorized_at timestamptz,
    authorized_by uuid,
    authorization_fingerprint varchar(64),
    authorization_generation varchar(64),
    enqueue_key varchar(200) NOT NULL,
    prompt_version varchar(32),
    model varchar(80),
    tokens_in integer,
    tokens_out integer,
    latency_ms integer,
    started_at timestamptz,
    finished_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, enqueue_key)
);
"""


@pytest.fixture
def db() -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(os.environ["DATABASE_URL"])
    connection = engine.connect()
    schema = f"m05e_{uuid.uuid4().hex}"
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
        public_jobs = connection.execute(
            text(
                """
                SELECT count(*)
                FROM public.agent_jobs
                WHERE user_id IN (SELECT id FROM public.users WHERE email LIKE :prefix)
                """
            ),
            {"prefix": f"{_EMAIL_PREFIX}%"},
        ).scalar()
        assert public_records is not None
        assert public_observations is not None
        assert public_users == 0
        assert public_jobs == 0
        connection.close()
        engine.dispose()


def test_owner_enqueues_once_per_key_without_changing_the_viewing(db: sessionmaker[Session]) -> None:
    user_id, property_id = _seed(db)
    actor = _actor(user_id)
    assert get_handler("organize_observation") is None
    with _tx(db) as session:
        created = create_viewing(session, actor, property_id, _moment(1), "原备注", _snapshot())
        added = add_observation(session, actor, created.id, ObservationCreate(content="窗边有潮渍"))
        stored = session.get(ViewingRecord, created.id)
        observation = session.get(ViewingObservation, added.id)
        assert stored is not None and observation is not None
        before_record = _record_fields(stored)
        before_observation = (observation.content, observation.observed_at, observation.created_at)
        first = enqueue_observation_organization(session, actor, created.id, _SAME_KEY)
        assert first.replayed is False
        job = _job(session, first.job_id)
        assert job["task_type"] == "organize_observation"
        assert job["target_type"] == "viewing_record"
        assert job["target_id"] == created.id
        assert job["enqueue_key"] == _SAME_KEY
        assert job["payload"] == {}
        repeated = enqueue_observation_organization(session, actor, created.id, _SAME_KEY)
        assert repeated.replayed is True
        assert repeated.job_id == first.job_id
        other_key = enqueue_observation_organization(session, actor, created.id, _OTHER_KEY)
        assert other_key.replayed is False
        assert other_key.job_id != first.job_id
        assert _job(session, other_key.job_id)["enqueue_key"] == _OTHER_KEY
        second_viewing = create_viewing(session, actor, property_id, _moment(3), None, _snapshot())
        with pytest.raises(AppError) as mismatch:
            enqueue_observation_organization(session, actor, second_viewing.id, _SAME_KEY)
        assert mismatch.value.code == "VALIDATION_FAILED"
        assert mismatch.value.details == [
            {"field": "Idempotency-Key", "issue": "mismatch"}
        ]
        assert _job_count(session) == 2
        session.refresh(stored)
        session.refresh(observation)
        assert _record_fields(stored) == before_record
        assert (observation.content, observation.observed_at, observation.created_at) == before_observation
    assert get_handler("organize_observation") is None


def test_missing_and_other_user_do_not_enqueue(db: sessionmaker[Session]) -> None:
    user_id, property_id = _seed(db)
    stranger_id, _other_property = _seed(db)
    owner = _actor(user_id)
    with _tx(db) as session:
        created = create_viewing(session, owner, property_id, _moment(1), None, _snapshot())
        with pytest.raises(AppError) as missing:
            enqueue_observation_organization(session, owner, uuid.uuid4(), _SAME_KEY)
        assert missing.value.code == "NOT_FOUND"
        with pytest.raises(AppError) as hidden:
            enqueue_observation_organization(session, _actor(stranger_id), created.id, _SAME_KEY)
        assert hidden.value.code == "OVERREACH"
        assert _job_count(session) == 0


def test_enqueue_follows_the_caller_transaction(db: sessionmaker[Session]) -> None:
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
    job_id = uuid.uuid4()
    try:
        user_id, property_id = _user_and_property(session)
        created = create_viewing(session, _actor(user_id), property_id, _moment(1), None, _snapshot())
        enqueued = enqueue_observation_organization(session, _actor(user_id), created.id, _SAME_KEY)
        job_id = enqueued.job_id
        assert enqueued.replayed is False
        assert _job(session, job_id)["enqueue_key"] == _SAME_KEY
        assert calls == {"commit": 0, "rollback": 0}
    finally:
        session.commit = original_commit  # type: ignore[method-assign]
        session.rollback = original_rollback  # type: ignore[method-assign]
        session.rollback()
        session.close()
    with _tx(db) as other:
        assert _job_count(other) == 0
        assert other.execute(text("SELECT id FROM agent_jobs WHERE id = :job_id"), {"job_id": job_id}).first() is None


def test_idempotency_key_length_follows_the_contract(db: sessionmaker[Session]) -> None:
    user_id, property_id = _seed(db)
    actor = _actor(user_id)
    short_key = "a" * 7
    long_key = "b" * 129
    minimum = "c" * 8
    maximum = "d" * 128
    with _tx(db) as session:
        created = create_viewing(session, actor, property_id, _moment(1), "原备注", _snapshot())
        stored = session.get(ViewingRecord, created.id)
        assert stored is not None
        before = _record_fields(stored)
        for key in (short_key, long_key):
            with pytest.raises(AppError) as caught:
                enqueue_observation_organization(session, actor, created.id, key)
            assert caught.value.code == "VALIDATION_FAILED"
            assert caught.value.details == [{"field": "Idempotency-Key", "issue": "invalid"}]
        assert _job_count(session) == 0
        lower = enqueue_observation_organization(session, actor, created.id, minimum)
        upper = enqueue_observation_organization(session, actor, created.id, maximum)
        assert lower.replayed is False
        assert upper.replayed is False
        assert _job(session, lower.job_id)["enqueue_key"] == minimum
        assert _job(session, upper.job_id)["enqueue_key"] == maximum
        session.refresh(stored)
        assert _record_fields(stored) == before


def _job(session: Session, job_id: uuid.UUID) -> dict[str, object]:
    row = session.execute(
        text(
            """
            SELECT task_type, target_type, target_id, enqueue_key, payload
            FROM agent_jobs
            WHERE id = :job_id
            """
        ),
        {"job_id": job_id},
    ).mappings().one()
    return dict(row)


def _job_count(session: Session) -> int:
    return int(session.scalar(text("SELECT count(*) FROM agent_jobs")) or 0)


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
        email="m05e@example.com",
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
