"""extract_contract_items handler. Verification rows stay in the fake source."""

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
from app.modules.agent.contract import (
    FORMAL_CONTRACT_DEFINITIONS,
    ContractValueHint,
    FakeContractSource,
    contract_task,
)
from app.modules.agent.gateway import AgentGateway, FakeMaterialModel
from app.modules.agent.jobs import enqueue, register_handler
from app.modules.agent.llm import FAILURE_SERVER, AgentContext, ModelCallError
from app.modules.agent.schemas import ContractItems
from app.modules.identity.models import User
from _ai_auth_support import active_scope_or_none, authorize_job
from app.worker_main import register_extract_contract_items_handler, run_contract_iteration

_PREFIX = "m11g-"
_CONTRACT = "每月租金4500元。"
_HINT = "档案租金提示9000"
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
CREATE TABLE callback_log (
    id uuid PRIMARY KEY,
    note text NOT NULL
);
"""


@pytest.fixture
def db() -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(os.environ["DATABASE_URL"])
    connection = engine.connect()
    schema = f"m11g_{uuid.uuid4().hex}"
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
        public_users = connection.execute(
            text("SELECT count(*) FROM public.users WHERE email LIKE :prefix"),
            {"prefix": f"{_PREFIX}%"},
        ).scalar()
        assert public_users == 0
        connection.close()
        engine.dispose()


def test_context_keeps_hints_out_of_contract_evidence(db: sessionmaker[Session]) -> None:
    task_id, job_id = _job(db)
    model = _model([{"items": _items(hit=True, miss=True)}])
    seen: dict[str, object] = {}

    def callback(_session: Session, job: object, items: ContractItems) -> None:
        seen["target_id"] = job.target_id  # type: ignore[attr-defined]
        seen["job_id"] = job.id  # type: ignore[attr-defined]
        seen["items"] = [
            (
                item.item_code,
                item.found,
                item.excerpt,
                None if item.locator is None else item.locator.model_dump(mode="json"),
                item.value_hint,
            )
            for item in items.items
        ]

    status = _run(db, _source(task_id), model, callback)
    assert status is not None and status.outcome == "succeeded" and status.dropped == 1
    assert isinstance(model.inner, FakeMaterialModel)
    sent = model.texts[0]
    for item in FORMAL_CONTRACT_DEFINITIONS:
        assert f"item_code={item.item_code} name={item.name} description={item.description}" in sent
    assert f"value={_HINT}" in sent
    assert _CONTRACT in sent
    rows = seen["items"]
    assert isinstance(rows, list) and len(rows) == 10
    assert [code for code, *_rest in rows] == [item.item_code for item in FORMAL_CONTRACT_DEFINITIONS]
    assert rows[0] == ("rent", True, "每月租金4500元", {"page": 1, "char_start": None, "char_end": None}, "4500")
    assert rows[1] == ("deposit", False, None, None, None)
    assert seen["target_id"] == task_id
    assert _status(db, job_id) == "succeeded"


def test_blank_contract_skips_the_model_and_returns_ten_misses(db: sessionmaker[Session]) -> None:
    task_id, job_id = _job(db)
    model = _model([{"items": _items()}])
    seen: list[tuple[str, bool]] = []

    def callback(_session: Session, _job: object, items: ContractItems) -> None:
        seen.extend((item.item_code, item.found) for item in items.items)

    status = _run(db, _source(task_id, contract_text="  "), model, callback)
    assert status is not None and status.outcome == "succeeded" and status.dropped == 0
    assert model.texts == []
    assert seen == [(item.item_code, False) for item in FORMAL_CONTRACT_DEFINITIONS]
    assert _status(db, job_id) == "succeeded"


def test_all_unfound_items_succeed(db: sessionmaker[Session]) -> None:
    task_id, job_id = _job(db)
    model = _model([{"items": _items()}])
    seen: list[bool] = []

    def callback(_session: Session, _job: object, items: ContractItems) -> None:
        seen.extend(item.found for item in items.items)
        assert all(item.excerpt is None for item in items.items)

    status = _run(db, _source(task_id), model, callback)
    assert status is not None and status.outcome == "succeeded"
    assert seen == [False] * 10
    assert _status(db, job_id) == "succeeded"


@pytest.mark.parametrize("kind", ["swapped", "duplicate", "extra"])
def test_wrong_item_codes_retry_without_the_callback(db: sessionmaker[Session], kind: str) -> None:
    task_id, job_id = _job(db)
    model = _model([{"items": _wrong_items(kind)}])
    called = {"count": 0}

    def callback(_session: Session, _job: object, _items: ContractItems) -> None:
        called["count"] += 1

    status = _run(db, _source(task_id), model, callback)
    assert status is not None and status.outcome == "failed"
    assert model.texts
    assert called["count"] == 0
    assert _status(db, job_id) == "queued"


def test_missing_task_cancels_without_model_or_callback(db: sessionmaker[Session]) -> None:
    _task_id, job_id = _job(db)
    model = _model([{"items": _items()}])
    called = {"count": 0}

    def callback(_session: Session, _job: object, _items: ContractItems) -> None:
        called["count"] += 1

    status = _run(db, FakeContractSource({}), model, callback)
    assert status is not None and status.outcome == "cancelled"
    assert model.texts == []
    assert called["count"] == 0
    row = _job_row(db, job_id)
    assert row["status"] == "cancelled"
    assert row["error_code"] == "target_invalid"


def test_payload_task_id_must_match_the_target(db: sessionmaker[Session]) -> None:
    task_id, job_id = _job(db, payload={"verification_task_id": str(uuid.uuid4()), "material_id": str(uuid.uuid4())})
    model = _model([{"items": _items()}])
    called = {"count": 0}

    def callback(_session: Session, _job: object, _items: ContractItems) -> None:
        called["count"] += 1

    status = _run(db, _source(task_id), model, callback)
    assert status is not None and status.outcome == "cancelled"
    assert model.texts == []
    assert called["count"] == 0
    assert _status(db, job_id) == "cancelled"


def test_retryable_model_failure_does_not_call_the_callback(db: sessionmaker[Session]) -> None:
    task_id, job_id = _job(db)
    model = _model([ModelCallError(FAILURE_SERVER)])
    called = {"count": 0}

    def callback(_session: Session, _job: object, _items: ContractItems) -> None:
        called["count"] += 1

    status = _run(db, _source(task_id), model, callback)
    assert status is not None and status.outcome == "failed"
    assert called["count"] == 0
    assert _status(db, job_id) == "queued"


def test_terminal_failure_does_not_call_the_callback(db: sessionmaker[Session]) -> None:
    task_id, job_id = _job(db)
    _attempts(db, job_id, 1)
    model = _model([ModelCallError(FAILURE_SERVER)])
    called = {"count": 0}

    def callback(_session: Session, _job: object, _items: ContractItems) -> None:
        called["count"] += 1

    status = _run(db, _source(task_id), model, callback)
    assert status is not None and status.outcome == "failed"
    assert called["count"] == 0
    assert _status(db, job_id) == "failed"


def test_callback_exception_rolls_back_the_completion(db: sessionmaker[Session]) -> None:
    task_id, job_id = _job(db)
    model = _model([{"items": _items()}])

    def callback(session: Session, _job: object, _items: ContractItems) -> None:
        session.execute(
            text("INSERT INTO callback_log (id, note) VALUES (:id, :note)"),
            {"id": uuid.uuid4(), "note": "kept"},
        )
        raise RuntimeError("stop")

    status = _run(db, _source(task_id), model, callback)
    assert status is not None and status.outcome == "failed"
    assert _notes(db) == []
    assert _status(db, job_id) == "queued"


def test_expired_worker_does_not_call_the_callback(db: sessionmaker[Session]) -> None:
    task_id, job_id = _job(db)
    moment = datetime.now(timezone.utc)
    model = _ExpireModel([{"items": _items()}], db, job_id, moment)
    called = {"count": 0}

    def callback(_session: Session, _job: object, _items: ContractItems) -> None:
        called["count"] += 1

    status = _run(db, _source(task_id), model, callback, moment)
    assert status is not None and status.outcome == "rejected"
    assert called["count"] == 0
    assert _status(db, job_id) == "running"


def test_contract_iteration_claims_only_contract_jobs(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    task_id = uuid.uuid4()
    others = [
        _enqueue(db, user_id, "cleanup_material_file", "material", "cleanup"),
        _enqueue(db, user_id, "extract_material", "material", "extract"),
        _enqueue(db, user_id, "organize_observation", "viewing_record", "organize"),
    ]
    contract_job = _enqueue(
        db,
        user_id,
        "extract_contract_items",
        "verification_task",
        "contract",
        target_id=task_id,
    )
    register_handler("cleanup_material_file", lambda _payload: None)
    register_handler("extract_material", _other_handler)
    register_handler("organize_observation", _other_handler)
    model = _model([{"items": _items()}])
    called = {"count": 0}

    def callback(_session: Session, job: object, _items: ContractItems) -> None:
        called["count"] += 1
        assert job.target_id == task_id  # type: ignore[attr-defined]

    status = _run(db, _source(task_id), model, callback)
    assert status is not None and status.outcome == "succeeded"
    assert called["count"] == 1
    assert _status(db, contract_job) == "succeeded"
    assert [_status(db, job_id) for job_id in others] == ["queued", "queued", "queued"]
    assert _run(db, _source(task_id), model, callback) is None


def _other_handler(*_args: object) -> None:
    raise AssertionError("other handler")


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


def _run(
    factory: sessionmaker[Session],
    source: FakeContractSource,
    model: object,
    callback: object,
    moment: datetime | None = None,
):
    register_extract_contract_items_handler(source, _gateway(model))
    now = moment or datetime.now(timezone.utc)
    scope = active_scope_or_none(factory, ("extract_contract_items",))
    return run_contract_iteration(
        factory,
        "worker-contract",
        now,
        callback=callback,
        clock=lambda: now,
        authorized_user_id=scope[0] if scope else None,
        authorization_generation=scope[1] if scope else None,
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


def _source(task_id: uuid.UUID, contract_text: str = _CONTRACT) -> FakeContractSource:
    return FakeContractSource(
        {
            task_id: contract_task(
                contract_text,
                (ContractValueHint("租金", _HINT),),
            )
        }
    )


def _items(*, hit: bool = False, miss: bool = False) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for item in FORMAL_CONTRACT_DEFINITIONS:
        if hit and item.item_code == "rent":
            rows.append(
                {
                    "item_code": item.item_code,
                    "found": True,
                    "excerpt": "每月租金4500元",
                    "locator": {"page": 1},
                    "value_hint": "4500",
                }
            )
        elif miss and item.item_code == "deposit":
            rows.append(
                {
                    "item_code": item.item_code,
                    "found": True,
                    "excerpt": _HINT,
                    "locator": {"page": 2},
                    "value_hint": _HINT,
                }
            )
        else:
            rows.append({"item_code": item.item_code, "found": False})
    return rows


def _wrong_items(kind: str) -> list[dict[str, object]]:
    codes = [item.item_code for item in FORMAL_CONTRACT_DEFINITIONS]
    if kind == "swapped":
        codes[0], codes[1] = codes[1], codes[0]
    elif kind == "duplicate":
        codes[1] = codes[0]
    elif kind == "extra":
        codes[1] = "bonus"
    return [{"item_code": code, "found": False} for code in codes]


def _job(
    factory: sessionmaker[Session],
    payload: dict[str, object] | None = None,
) -> tuple[uuid.UUID, uuid.UUID]:
    user_id = _user(factory)
    task_id = uuid.uuid4()
    body = {"material_id": str(uuid.uuid4())}
    if payload is not None:
        body = payload
    job_id = _enqueue(
        factory,
        user_id,
        "extract_contract_items",
        "verification_task",
        uuid.uuid4().hex,
        target_id=task_id,
        payload=body,
    )
    return task_id, job_id


def _enqueue(
    factory: sessionmaker[Session],
    user_id: uuid.UUID,
    task_type: str,
    target_type: str,
    key: str,
    target_id: uuid.UUID | None = None,
    payload: dict[str, object] | None = None,
) -> uuid.UUID:
    with _tx(factory) as session:
        result = enqueue(
            session,
            task_type=task_type,
            target_type=target_type,
            target_id=target_id or uuid.uuid4(),
            user_id=user_id,
            enqueue_key=key,
            payload={} if payload is None else payload,
        )
        if task_type != "cleanup_material_file":
            authorize_job(session, result.id, user_id)
    return result.id


def _user(factory: sessionmaker[Session]) -> uuid.UUID:
    with _tx(factory) as session:
        user = User(
            email=f"{_PREFIX}{uuid.uuid4().hex}@example.com",
            password_hash="not-used",
            display_name="Stella",
        )
        session.add(user)
        session.flush()
        return user.id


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


def _status(factory: sessionmaker[Session], job_id: uuid.UUID) -> str:
    return str(_job_row(factory, job_id)["status"])


def _job_row(factory: sessionmaker[Session], job_id: uuid.UUID) -> dict:
    session = factory()
    try:
        row = session.execute(
            text("SELECT status, error_code FROM agent_jobs WHERE id = :id"),
            {"id": job_id},
        ).mappings().one()
    finally:
        session.close()
    return dict(row)


def _notes(factory: sessionmaker[Session]) -> list[str]:
    session = factory()
    try:
        return list(session.scalars(text("SELECT note FROM callback_log")))
    finally:
        session.close()
