"""organize_observation handler. Viewing tables live in a throwaway schema."""

import os
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.core.settings import Settings
from app.db.session import create_db_engine
from app.modules.agent.cleanup import make_cleanup_handler
from app.modules.agent.gateway import AgentGateway, FakeMaterialModel
from app.modules.agent.jobs import enqueue, register_handler
from app.modules.agent.llm import FAILURE_SERVER, AgentContext, ModelCallError
from app.modules.agent.schemas import Claims
from app.modules.archive.item_models import InformationItem
from app.modules.identity.models import User
from app.modules.identity.schemas import CurrentUser
from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property
from app.modules.viewing.models import ViewingObservation, ViewingRecord
from app.modules.viewing.schemas import ChecklistItem
from app.modules.viewing.service import ChecklistSnapshot, create_viewing
from _ai_auth_support import active_scope, authorize_job
from app.worker_main import (
    register_organize_observation_handler,
    run_claim_iteration,
    run_iteration,
    run_organize_iteration,
)

_PREFIX = "m11f-"
_EARLY = "较早的观察全文"
_LATE = "较晚的观察全文"
_ITEM = "已确认层高"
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
CREATE TABLE information_items (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    property_id uuid NOT NULL REFERENCES properties(id),
    item_code varchar(64),
    name varchar(120) NOT NULL,
    category varchar(32) NOT NULL,
    nature varchar(32) NOT NULL,
    unit varchar(16),
    condition_label varchar(200),
    group_id uuid,
    value_text text,
    value_num numeric(14, 4),
    value_bool boolean,
    baseline_value_text text,
    baseline_value_num numeric(14, 4),
    baseline_value_bool boolean,
    baseline_assertion_id uuid,
    confirm_status varchar(16) NOT NULL DEFAULT 'pending',
    status_before_exclusion varchar(16),
    confirmed_at timestamptz,
    excluded_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE source_assertions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    item_id uuid NOT NULL,
    source_status varchar(16) NOT NULL
);
CREATE TABLE difference_records (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    item_id uuid NOT NULL,
    status varchar(16) NOT NULL
);
CREATE TABLE callback_log (
    id uuid PRIMARY KEY,
    note text NOT NULL
);
"""


@pytest.fixture
def db() -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(os.environ["DATABASE_URL"])
    connection = engine.connect()
    schema = f"m11f_{uuid.uuid4().hex}"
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
        assert connection.execute(text("SELECT to_regclass('public.viewing_records')")).scalar() is not None
        assert connection.execute(text("SELECT to_regclass('public.viewing_observations')")).scalar() is not None
        public_users = connection.execute(
            text("SELECT count(*) FROM public.users WHERE email LIKE :prefix"),
            {"prefix": f"{_PREFIX}%"},
        ).scalar()
        assert public_users == 0
        connection.close()
        engine.dispose()


def test_observations_reach_the_model_and_filtered_claims_reach_the_callback(
    db: sessionmaker[Session],
) -> None:
    viewing_id, _job_id = _world(db)
    early_id = _observation_id(db, viewing_id, _EARLY)
    model = _model([{"claims": [_claim(_EARLY), _claim(_ITEM)]}])
    seen: dict[str, object] = {}

    def callback(session: Session, user: CurrentUser, job: object, claims: Claims) -> None:
        seen["user_id"] = user.id
        seen["target_id"] = job.target_id  # type: ignore[attr-defined]
        seen["job_id"] = job.id  # type: ignore[attr-defined]
        seen["excerpts"] = [item.excerpt for item in claims.claims]
        seen["sources"] = [item.source_observation_id for item in claims.claims]
        assert session.execute(text("SELECT count(*) FROM source_assertions")).scalar() == 0

    status = _run(db, model, callback)
    assert status is not None and status.outcome == "succeeded" and status.dropped == 1
    assert isinstance(model.inner, FakeMaterialModel)
    text_sent = model.texts[0]
    assert text_sent.index(_EARLY) < text_sent.index(_LATE)
    assert f"name={_ITEM}" in text_sent
    assert "item_code=rent_monthly" in text_sent
    assert "confirm_status=pending" in text_sent
    assert "has_open_difference=False" in text_sent
    assert "effective=False" in text_sent
    assert seen["excerpts"] == [_EARLY]
    assert seen["sources"] == [early_id]
    assert seen["target_id"] == viewing_id
    assert _job(db, seen["job_id"])["status"] == "succeeded"  # type: ignore[arg-type]
    assert _assertions(db) == 0
    assert _material_tables_untouched(db, viewing_id)


def test_model_supplied_observation_id_is_replaced_by_trusted_match(
    db: sessionmaker[Session],
) -> None:
    viewing_id, _job_id = _world(db)
    early_id = _observation_id(db, viewing_id, _EARLY)
    late_id = _observation_id(db, viewing_id, _LATE)
    model = _model([{"claims": [_claim(_EARLY, source_observation_id=late_id)]}])
    seen: list[object] = []

    def callback(_session: Session, _user: CurrentUser, _job: object, claims: Claims) -> None:
        seen.extend(item.source_observation_id for item in claims.claims)

    status = _run(db, model, callback)
    assert status is not None and status.outcome == "succeeded"
    assert seen == [early_id]
    assert early_id != late_id


def test_claim_iteration_runs_organize_and_preserves_source(db: sessionmaker[Session]) -> None:
    viewing_id, job_id = _world(db)
    early_id = _observation_id(db, viewing_id, _EARLY)
    model = _model([{"claims": [_claim(_EARLY)]}])
    seen: dict[str, object] = {}

    def callback(session: Session, job: object, claims: Claims) -> None:
        seen["target_id"] = job.target_id  # type: ignore[attr-defined]
        seen["sources"] = [item.source_observation_id for item in claims.claims]
        assert session.execute(text("SELECT count(*) FROM source_assertions")).scalar() == 0

    register_organize_observation_handler(db, _gateway(model))
    now = datetime.now(timezone.utc)
    owner_id, generation = active_scope(db, ("organize_observation",))
    status = run_claim_iteration(
        db,
        "worker-claim",
        now,
        callback=callback,
        clock=lambda: now,
        authorized_user_id=owner_id,
        authorization_generation=generation,
    )
    assert status is not None and status.outcome == "succeeded"
    assert seen["target_id"] == viewing_id
    assert seen["sources"] == [early_id]
    assert _job(db, job_id)["status"] == "succeeded"


def test_empty_claims_succeed(db: sessionmaker[Session]) -> None:
    _viewing, job_id = _world(db)
    model = _model([{"claims": []}])
    seen: list[int] = []

    def callback(_session: Session, _user: CurrentUser, _job: object, claims: Claims) -> None:
        seen.append(len(claims.claims))

    status = _run(db, model, callback)
    assert status is not None and status.outcome == "succeeded" and status.dropped == 0
    assert seen == [0]
    assert _job(db, job_id)["status"] == "succeeded"


def test_no_observations_skip_the_model_and_succeed(db: sessionmaker[Session]) -> None:
    _viewing, job_id = _world(db, observations=False)
    model = _model([{"claims": [_claim(_EARLY)]}])
    seen: list[int] = []

    def callback(_session: Session, _user: CurrentUser, _job: object, claims: Claims) -> None:
        seen.append(len(claims.claims))

    status = _run(db, model, callback)
    assert status is not None and status.outcome == "succeeded"
    assert model.texts == []
    assert seen == [0]
    assert _job(db, job_id)["status"] == "succeeded"


@pytest.mark.parametrize("setup", ["missing", "foreign", "mismatch"])
def test_invalid_target_cancels_without_model_or_callback(db: sessionmaker[Session], setup: str) -> None:
    job_id = _invalid(db, setup)
    model = _model([{"claims": [_claim(_EARLY)]}])
    called = {"count": 0}

    def callback(_session: Session, _user: CurrentUser, _job: object, _claims: Claims) -> None:
        called["count"] += 1

    status = _run(db, model, callback)
    assert status is not None and status.outcome == "cancelled"
    assert model.texts == []
    assert called["count"] == 0
    row = _job(db, job_id)
    assert row["status"] == "cancelled"
    assert row["error_code"] == "target_invalid"


def test_retryable_failure_leaves_the_viewing_unchanged(db: sessionmaker[Session]) -> None:
    viewing_id, job_id = _world(db)
    before = _viewing_snapshot(db, viewing_id)
    model = _model([ModelCallError(FAILURE_SERVER)])
    status = _run(db, model, _unused_callback)
    assert status is not None and status.outcome == "failed"
    assert model.texts
    assert _job(db, job_id)["status"] == "queued"
    assert _viewing_snapshot(db, viewing_id) == before
    assert _item_status(db) == "pending"


def test_terminal_failure_does_not_change_the_viewing_or_material_state(db: sessionmaker[Session]) -> None:
    viewing_id, job_id = _world(db)
    _attempts(db, job_id, 1)
    before = _viewing_snapshot(db, viewing_id)
    model = _model([ModelCallError(FAILURE_SERVER)])
    status = _run(db, model, _unused_callback)
    assert status is not None and status.outcome == "failed"
    assert _job(db, job_id)["status"] == "failed"
    assert _viewing_snapshot(db, viewing_id) == before
    assert _item_status(db) == "pending"
    assert _assertions(db) == 0


def test_callback_exception_rolls_back(db: sessionmaker[Session]) -> None:
    _viewing, job_id = _world(db)
    model = _model([{"claims": [_claim(_EARLY)]}])

    def callback(session: Session, _user: CurrentUser, _job: object, _claims: Claims) -> None:
        session.execute(
            text("INSERT INTO callback_log (id, note) VALUES (:id, :note)"),
            {"id": uuid.uuid4(), "note": "kept"},
        )
        raise RuntimeError("stop")

    status = _run(db, model, callback)
    assert status is not None and status.outcome == "failed"
    assert _notes(db) == []
    assert _job(db, job_id)["status"] == "queued"
    assert _assertions(db) == 0


def test_expired_worker_does_not_call_the_callback(db: sessionmaker[Session]) -> None:
    viewing_id, job_id = _world(db)
    moment = datetime.now(timezone.utc)
    model = _ExpireModel([{"claims": [_claim(_EARLY)]}], db, job_id, moment)
    called = {"count": 0}

    def callback(_session: Session, _user: CurrentUser, _job: object, _claims: Claims) -> None:
        called["count"] += 1

    status = _run(db, model, callback, moment)
    assert status is not None and status.outcome == "rejected"
    assert called["count"] == 0
    assert _job(db, job_id)["status"] == "running"
    assert _viewing_snapshot(db, viewing_id)[0] == (_EARLY, _LATE)


def test_cleanup_iteration_still_completes(db: sessionmaker[Session]) -> None:
    user_id, _property_id, _viewing_id, _job_id = _seed_record(db)
    with _tx(db) as session:
        result = enqueue(
            session,
            task_type="cleanup_material_file",
            target_type="material",
            target_id=uuid.uuid4(),
            user_id=user_id,
            enqueue_key="cleanup",
            payload={"material_id": "m-1", "storage_key": None},
        )
        job_id = result.id
    register_handler("cleanup_material_file", make_cleanup_handler(_Storage()))
    run_iteration(db, "worker-cleanup", datetime.now(timezone.utc), ("cleanup_material_file",))
    assert _job(db, job_id)["status"] == "succeeded"


class _Storage:
    def delete(self, key: str) -> None:
        raise AssertionError(key)


class _RecordingModel:
    def __init__(self, steps: list[object]) -> None:
        self.inner = FakeMaterialModel(steps)  # type: ignore[arg-type]
        self.texts: list[str] = []

    def complete(
        self,
        context: AgentContext,
        *,
        repair_error: str | None,
        timeout_seconds: float,
    ) -> Mapping[str, object]:
        self.texts.append(context.text)
        return self.inner.complete(context, repair_error=repair_error, timeout_seconds=timeout_seconds)


class _ExpireModel(_RecordingModel):
    def __init__(
        self,
        steps: list[object],
        factory: sessionmaker[Session],
        job_id: uuid.UUID,
        moment: datetime,
    ) -> None:
        super().__init__(steps)
        self.factory = factory
        self.job_id = job_id
        self.moment = moment

    def complete(
        self,
        context: AgentContext,
        *,
        repair_error: str | None,
        timeout_seconds: float,
    ) -> Mapping[str, object]:
        session = self.factory()
        try:
            session.execute(
                text("UPDATE agent_jobs SET lease_expires_at = :lease WHERE id = :id"),
                {"id": self.job_id, "lease": self.moment - timedelta(seconds=1)},
            )
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
        return super().complete(context, repair_error=repair_error, timeout_seconds=timeout_seconds)


def _unused_callback(_session: Session, _user: CurrentUser, _job: object, _claims: Claims) -> None:
    raise AssertionError("callback")


def _run(factory: sessionmaker[Session], model: object, callback: object, moment: datetime | None = None):
    register_organize_observation_handler(factory, _gateway(model))
    now = moment or datetime.now(timezone.utc)
    owner_id, generation = active_scope(factory, ("organize_observation",))
    return run_organize_iteration(
        factory,
        "worker-organize",
        now,
        callback=callback,
        clock=lambda: now,
        authorized_user_id=owner_id,
        authorization_generation=generation,
    )


def _gateway(model: object) -> AgentGateway:
    settings = Settings(
        _env_file=None,
        database_url=os.environ["DATABASE_URL"],
        llm_enabled=True,
        llm_api_key="test-key",
        llm_model="fake",
        llm_max_calls_per_job=3,
    )
    return AgentGateway(settings, model)  # type: ignore[arg-type]


def _model(steps: list[object]) -> _RecordingModel:
    return _RecordingModel(steps)


def _claim(excerpt: str, source_observation_id: uuid.UUID | None = None) -> dict[str, object]:
    claim: dict[str, object] = {
        "claim_type": "condition",
        "content": excerpt,
        "excerpt": excerpt,
        "locator": {},
        "relation_to_existing": "uncertain",
        "confidence": 0.4,
        "uncertainty_note": "",
    }
    if source_observation_id is not None:
        claim["source_observation_id"] = str(source_observation_id)
    return claim


def _world(
    factory: sessionmaker[Session],
    *,
    observations: bool = True,
    payload: dict[str, object] | None = None,
) -> tuple[uuid.UUID, uuid.UUID]:
    user_id, property_id, viewing_id, _owner = _seed_record(factory, observations=observations)
    with _tx(factory) as session:
        session.add(
            InformationItem(
                property_id=property_id,
                name=_ITEM,
                category="space",
                nature="fact",
                value_text="2.8米",
                confirm_status="pending",
            )
        )
        job = enqueue(
            session,
            task_type="organize_observation",
            target_type="viewing_record",
            target_id=viewing_id,
            user_id=user_id,
            enqueue_key=uuid.uuid4().hex,
            payload={} if payload is None else payload,
        )
        authorize_job(session, job.id, user_id)
    return viewing_id, job.id


def _invalid(factory: sessionmaker[Session], setup: str) -> uuid.UUID:
    user_id, _property_id, viewing_id, _owner = _seed_record(factory)
    target = viewing_id
    owner = user_id
    payload: dict[str, object] = {}
    if setup == "missing":
        target = uuid.uuid4()
    elif setup == "foreign":
        stranger, _other_property, _other_viewing, _other_owner = _seed_record(factory, prefix="other")
        owner = stranger
    elif setup == "mismatch":
        payload = {"viewing_record_id": str(uuid.uuid4())}
    with _tx(factory) as session:
        job = enqueue(
            session,
            task_type="organize_observation",
            target_type="viewing_record",
            target_id=target,
            user_id=owner,
            enqueue_key=uuid.uuid4().hex,
            payload=payload,
        )
        authorize_job(session, job.id, owner)
    return job.id


def _seed_record(
    factory: sessionmaker[Session],
    *,
    observations: bool = True,
    prefix: str = "main",
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, CurrentUser]:
    with _tx(factory) as session:
        user = User(
            email=f"{_PREFIX}{prefix}-{uuid.uuid4().hex}@example.com",
            password_hash="not-used",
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
        actor = CurrentUser(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            role="user",
            created_at=datetime.now(timezone.utc),
        )
        created = create_viewing(
            session,
            actor,
            prop.id,
            datetime(2026, 6, 1, tzinfo=timezone.utc),
            "原备注",
            _snapshot(),
        )
        if observations:
            late = datetime(2026, 6, 3, tzinfo=timezone.utc)
            early = datetime(2026, 6, 2, tzinfo=timezone.utc)
            session.add(
                ViewingObservation(
                    viewing_record_id=created.id,
                    content=_LATE,
                    observed_at=late,
                    created_at=late,
                )
            )
            session.add(
                ViewingObservation(
                    viewing_record_id=created.id,
                    content=_EARLY,
                    observed_at=early,
                    created_at=early,
                )
            )
        return user.id, prop.id, created.id, actor


def _snapshot() -> ChecklistSnapshot:
    return ChecklistSnapshot(
        items=(
            ChecklistItem(
                id=uuid.uuid4(),
                text="核对层高",
                source_type="requirement",
                source_ref=uuid.uuid4(),
                checked=False,
                note=None,
                order=0,
            ),
        ),
        generated_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
    )


def _attempts(factory: sessionmaker[Session], job_id: uuid.UUID, maximum: int) -> None:
    with _tx(factory) as session:
        session.execute(
            text("UPDATE agent_jobs SET max_attempts = :maximum WHERE id = :id"),
            {"id": job_id, "maximum": maximum},
        )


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


def _job(factory: sessionmaker[Session], job_id: uuid.UUID) -> dict:
    session = factory()
    try:
        row = session.execute(
            text("SELECT status, error_code FROM agent_jobs WHERE id = :id"),
            {"id": job_id},
        ).mappings().one()
    finally:
        session.close()
    return dict(row)


def _observation_id(factory: sessionmaker[Session], viewing_id: uuid.UUID, content: str) -> uuid.UUID:
    session = factory()
    try:
        return session.execute(
            text(
                "SELECT id FROM viewing_observations "
                "WHERE viewing_record_id = :vid AND content = :content"
            ),
            {"vid": viewing_id, "content": content},
        ).scalar_one()
    finally:
        session.close()


def _viewing_snapshot(factory: sessionmaker[Session], viewing_id: uuid.UUID) -> tuple[object, ...]:
    session = factory()
    try:
        record = session.get(ViewingRecord, viewing_id)
        assert record is not None
        observations = session.scalars(
            text(
                """
                SELECT content FROM viewing_observations
                WHERE viewing_record_id = :id
                ORDER BY observed_at, created_at, id
                """
            ),
            {"id": viewing_id},
        ).all()
        return (tuple(observations), record.remark, record.checklist, record.updated_at)
    finally:
        session.close()


def _item_status(factory: sessionmaker[Session]) -> str:
    session = factory()
    try:
        return str(session.scalar(text("SELECT confirm_status FROM information_items")))
    finally:
        session.close()


def _assertions(factory: sessionmaker[Session]) -> int:
    session = factory()
    try:
        return int(session.scalar(text("SELECT count(*) FROM source_assertions")) or 0)
    finally:
        session.close()


def _notes(factory: sessionmaker[Session]) -> list[str]:
    session = factory()
    try:
        return list(session.scalars(text("SELECT note FROM callback_log")))
    finally:
        session.close()


def _material_tables_untouched(factory: sessionmaker[Session], viewing_id: uuid.UUID) -> bool:
    session = factory()
    try:
        record = session.get(ViewingRecord, viewing_id)
        assertions = int(session.scalar(text("SELECT count(*) FROM source_assertions")) or 0)
        return record is not None and record.remark == "原备注" and assertions == 0
    finally:
        session.close()
