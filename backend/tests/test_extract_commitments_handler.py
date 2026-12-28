"""extract_commitments handler. Communication rows stay in the fake source."""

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
from app.modules.agent.commitments import (
    CommunicationLocator,
    CommunicationValueSummary,
    CommunicationVersionContext,
    FakeCommunicationSource,
    make_extract_commitments_handler,
    save_commitment_result,
)
from app.modules.agent.execution import execute_claimed
from app.modules.agent.gateway import AgentGateway, FakeMaterialModel
from app.modules.agent.jobs import ClaimedJob, enqueue, register_handler
from app.modules.agent.llm import FAILURE_SERVER, AgentContext, ModelCallError
from app.modules.identity.models import User
from _ai_auth_support import active_scope, active_scope_or_none, authorize_job
from app.worker_main import (
    register_extract_commitments_handler,
    run_claim_iteration,
    run_commitments_iteration,
)

_PREFIX = "m11h-"
_WORKER = "worker-commitments"
_VERSION = "中介说可以谈到4200。"
_EXCERPT = "可以谈到4200"
_LOCATOR = "定位标记甲"
_SUMMARY = "档案租金9000"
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
"""


@pytest.fixture
def db() -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(os.environ["DATABASE_URL"])
    connection = engine.connect()
    schema = f"m11h_{uuid.uuid4().hex}"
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


def test_valid_claims_are_stored_and_the_job_succeeds(db: sessionmaker[Session]) -> None:
    version_id, job_id = _job(db, match_version=True)
    model = _model([{"claims": [_claim(_EXCERPT)]}])
    status = _run(db, _source(version_id), model)
    assert status is not None and status.outcome == "succeeded" and status.dropped == 0
    stored = _result(db, job_id)
    assert stored == {"claims": [_stored_claim(_EXCERPT)]}
    assert _status(db, job_id) == "succeeded"


def test_claim_iteration_runs_commitments_and_clears_viewing_source(
    db: sessionmaker[Session],
) -> None:
    version_id, job_id = _job(db, match_version=True)
    model = _model([{"claims": [_claim(_EXCERPT)]}])
    seen: dict[str, object] = {}

    def callback(_session: Session, job: object, output: object) -> None:
        from app.modules.agent.schemas import Claims

        assert isinstance(output, Claims)
        seen["target_id"] = job.target_id  # type: ignore[attr-defined]
        seen["sources"] = [item.source_observation_id for item in output.claims]

    register_extract_commitments_handler(_source(version_id), _gateway(model))
    now = datetime.now(timezone.utc)
    owner_id, generation = active_scope(db, ("extract_commitments",))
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
    assert seen == {"target_id": version_id, "sources": [None]}
    assert _status(db, job_id) == "succeeded"


def test_blank_text_skips_the_model_and_stores_empty_claims(db: sessionmaker[Session]) -> None:
    version_id, job_id = _job(db)
    model = _model([{"claims": [_claim(_EXCERPT)]}])
    status = _run(db, _source(version_id, version_text="  "), model)
    assert status is not None and status.outcome == "succeeded" and status.dropped == 0
    assert model.texts == []
    assert _result(db, job_id) == {"claims": []}
    assert _status(db, job_id) == "succeeded"


def test_context_uses_the_prompt_and_evidence_is_only_the_version(
    db: sessionmaker[Session],
) -> None:
    version_id, job_id = _job(db)
    model = _model(
        [
            {
                "claims": [
                    _claim(_EXCERPT),
                    _claim(_LOCATOR, content="定位"),
                    _claim(_SUMMARY, content="旧租金"),
                ]
            }
        ]
    )
    status = _run(db, _source(version_id), model)
    assert status is not None and status.outcome == "succeeded" and status.dropped == 2
    sent = model.texts[0]
    caller = sent.split("【调用方输入】\n", maxsplit=1)[1]
    assert sent.startswith("prompt_version: agent4.5\n")
    assert "沟通承诺提取" in sent
    assert _VERSION in caller
    assert f"detail={_LOCATOR}" in caller
    assert f"summary={_SUMMARY}" in caller
    assert "item_code=rent_monthly" in caller
    stored = _result(db, job_id)
    assert stored == {"claims": [_stored_claim(_EXCERPT)]}
    assert _LOCATOR not in str(stored)
    assert _SUMMARY not in str(stored)
    assert _status(db, job_id) == "succeeded"


def test_every_invalid_excerpt_still_succeeds_with_empty_claims(db: sessionmaker[Session]) -> None:
    version_id, job_id = _job(db)
    model = _model([{"claims": [_claim(_LOCATOR), _claim(_SUMMARY)]}])
    status = _run(db, _source(version_id), model)
    assert status is not None and status.outcome == "succeeded" and status.dropped == 2
    assert _result(db, job_id) == {"claims": []}
    assert _status(db, job_id) == "succeeded"


def test_wrong_task_type_cancels_without_a_result(db: sessionmaker[Session]) -> None:
    _assert_type_cancel(db, task_type="organize_observation", target_type="viewing_record")


def test_wrong_target_type_cancels_without_a_result(db: sessionmaker[Session]) -> None:
    _assert_type_cancel(db, task_type="extract_commitments", target_type="material")


def test_payload_version_must_match_the_target(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    version_id = uuid.uuid4()
    job_id = _enqueue(
        db,
        user_id,
        "extract_commitments",
        "communication_version",
        uuid.uuid4().hex,
        target_id=version_id,
        payload={
            "communication_version_id": str(uuid.uuid4()),
            "material_id": str(version_id),
        },
    )
    model = _model([{"claims": [_claim(_EXCERPT)]}])
    status = _run(db, _source(version_id), model)
    assert status is not None and status.outcome == "cancelled"
    assert model.texts == []
    assert _result(db, job_id) is None
    row = _job_row(db, job_id)
    assert row["status"] == "cancelled"
    assert row["error_code"] == "target_invalid"


def test_missing_version_cancels_without_a_result(db: sessionmaker[Session]) -> None:
    _version_id, job_id = _job(db)
    model = _model([{"claims": [_claim(_EXCERPT)]}])
    status = _run(db, FakeCommunicationSource({}), model)
    assert status is not None and status.outcome == "cancelled"
    assert model.texts == []
    assert _result(db, job_id) is None
    assert _status(db, job_id) == "cancelled"


def test_schema_repair_failure_requeues_without_a_result(db: sessionmaker[Session]) -> None:
    version_id, job_id = _job(db)
    invalid = {"claims": [{"claim_type": "commitment"}]}
    model = _model([invalid, invalid])
    status = _run(db, _source(version_id), model)
    assert status is not None and status.outcome == "failed"
    assert len(model.texts) == 2
    assert model.repairs[0] is None
    assert model.repairs[1]
    assert _result(db, job_id) is None
    assert _status(db, job_id) == "queued"


def test_model_failure_requeues_without_a_result(db: sessionmaker[Session]) -> None:
    version_id, job_id = _job(db)
    model = _model([ModelCallError(FAILURE_SERVER)])
    status = _run(db, _source(version_id), model)
    assert status is not None and status.outcome == "failed"
    assert _result(db, job_id) is None
    assert _status(db, job_id) == "queued"


def test_callback_exception_rolls_back_the_result_and_completion(
    db: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    version_id, job_id = _job(db)
    model = _model([{"claims": [_claim(_EXCERPT)]}])

    def boom(session: Session, job: ClaimedJob, output: object) -> None:
        save_commitment_result(session, job, output)
        raise RuntimeError("stop")

    monkeypatch.setattr("app.worker_main.save_commitment_result", boom)
    status = _run(db, _source(version_id), model)
    assert status is not None and status.outcome == "failed"
    assert _result(db, job_id) is None
    assert _status(db, job_id) == "queued"


def test_expired_lease_does_not_store_a_result(db: sessionmaker[Session]) -> None:
    version_id, job_id = _job(db)
    moment = datetime.now(timezone.utc)
    model = _LeaseModel([{"claims": [_claim(_EXCERPT)]}], db, job_id, moment)
    status = _run(db, _source(version_id), model, moment)
    assert status is not None and status.outcome == "rejected"
    assert _result(db, job_id) is None
    assert _status(db, job_id) == "running"


def test_other_worker_cannot_store_a_result(db: sessionmaker[Session]) -> None:
    version_id, job_id = _job(db)
    moment = datetime.now(timezone.utc)
    model = _WorkerModel([{"claims": [_claim(_EXCERPT)]}], db, job_id)
    status = _run(db, _source(version_id), model, moment)
    assert status is not None and status.outcome == "rejected"
    assert _result(db, job_id) is None
    assert _status(db, job_id) == "running"


def test_commitments_iteration_claims_only_commitment_jobs(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    version_id = uuid.uuid4()
    others = [
        _enqueue(db, user_id, "cleanup_material_file", "material", "cleanup"),
        _enqueue(db, user_id, "extract_material", "material", "extract"),
        _enqueue(db, user_id, "organize_observation", "viewing_record", "organize"),
        _enqueue(db, user_id, "extract_contract_items", "verification_task", "contract"),
    ]
    commitment_job = _enqueue(
        db,
        user_id,
        "extract_commitments",
        "communication_version",
        "commitment",
        target_id=version_id,
    )
    register_handler("cleanup_material_file", lambda _payload: None)
    register_handler("extract_material", _other_handler)
    register_handler("organize_observation", _other_handler)
    register_handler("extract_contract_items", _other_handler)
    model = _model([{"claims": [_claim(_EXCERPT)]}])
    status = _run(db, _source(version_id), model)
    assert status is not None and status.outcome == "succeeded"
    assert _status(db, commitment_job) == "succeeded"
    assert _result(db, commitment_job) == {"claims": [_stored_claim(_EXCERPT)]}
    assert [_status(db, job_id) for job_id in others] == ["queued", "queued", "queued", "queued"]
    assert _run(db, _source(version_id), model) is None


def test_alignment_hints_reach_result_json_when_present(db: sessionmaker[Session]) -> None:
    version_id, job_id = _job(db)
    model = _model(
        [
            {
                "claims": [
                    _claim(
                        _EXCERPT,
                        target_item_code="rent_monthly",
                        target_item_name="月租金",
                        condition_label="整租",
                    )
                ]
            }
        ]
    )
    status = _run(db, _source(version_id), model)
    assert status is not None and status.outcome == "succeeded"
    stored = _result(db, job_id)
    claim = stored["claims"][0]
    assert claim["target_item_code"] == "rent_monthly"
    assert claim["target_item_name"] == "月租金"
    assert claim["condition_label"] == "整租"


def _other_handler(*_args: object) -> None:
    raise AssertionError("other handler")


def _assert_type_cancel(factory: sessionmaker[Session], *, task_type: str, target_type: str) -> None:
    user_id = _user(factory)
    version_id = uuid.uuid4()
    job_id = _enqueue(factory, user_id, task_type, target_type, uuid.uuid4().hex, target_id=version_id)
    moment = datetime.now(timezone.utc)
    _mark_running(factory, job_id, moment)
    model = _model([{"claims": [_claim(_EXCERPT)]}])
    handler = make_extract_commitments_handler(_source(version_id), _gateway(model))
    claimed = ClaimedJob(
        id=job_id,
        user_id=user_id,
        task_type=task_type,
        target_type=target_type,
        target_id=version_id,
        status="running",
        attempt=1,
        max_attempts=3,
        worker_id=_WORKER,
        lease_expires_at=moment + timedelta(minutes=5),
        started_at=moment,
        enqueue_key="direct",
    )
    status = execute_claimed(
        factory,
        claimed,
        {},
        handler,
        save_commitment_result,
        source_text="不应作为证据",
        clock=lambda: moment,
    )
    assert status.outcome == "cancelled"
    assert model.texts == []
    assert _result(factory, job_id) is None
    row = _job_row(factory, job_id)
    assert row["status"] == "cancelled"
    assert row["error_code"] == "target_invalid"


class _RecordingModel:
    def __init__(self, steps: list[object]) -> None:
        self.inner = FakeMaterialModel(steps)  # type: ignore[arg-type]
        self.texts: list[str] = []
        self.repairs: list[str | None] = []

    def complete(
        self,
        context: AgentContext,
        *,
        repair_error: str | None,
        timeout_seconds: float,
    ) -> Mapping[str, object]:
        self.texts.append(context.text)
        self.repairs.append(repair_error)
        return self.inner.complete(context, repair_error=repair_error, timeout_seconds=timeout_seconds)


class _LeaseModel(_RecordingModel):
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
        _touch_job(self.factory, self.job_id, lease=self.moment - timedelta(seconds=1))
        return super().complete(context, repair_error=repair_error, timeout_seconds=timeout_seconds)


class _WorkerModel(_RecordingModel):
    def __init__(self, steps: list[object], factory: sessionmaker[Session], job_id: uuid.UUID) -> None:
        super().__init__(steps)
        self.factory = factory
        self.job_id = job_id

    def complete(
        self,
        context: AgentContext,
        *,
        repair_error: str | None,
        timeout_seconds: float,
    ) -> Mapping[str, object]:
        _touch_job(self.factory, self.job_id, worker_id="worker-other")
        return super().complete(context, repair_error=repair_error, timeout_seconds=timeout_seconds)


def _run(
    factory: sessionmaker[Session],
    source: FakeCommunicationSource,
    model: object,
    moment: datetime | None = None,
):
    register_extract_commitments_handler(source, _gateway(model))
    now = moment or datetime.now(timezone.utc)
    scope = active_scope_or_none(factory, ("extract_commitments",))
    return run_commitments_iteration(
        factory,
        _WORKER,
        now,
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


def _source(version_id: uuid.UUID, version_text: str = _VERSION) -> FakeCommunicationSource:
    return FakeCommunicationSource(
        {
            version_id: CommunicationVersionContext(
                version_text,
                (CommunicationLocator("微信记录", _LOCATOR),),
                (CommunicationValueSummary("租金", _SUMMARY),),
            )
        }
    )


def _claim(
    excerpt: str,
    content: str = "可谈到4200",
    *,
    target_item_code: str | None = None,
    target_item_name: str | None = None,
    condition_label: str | None = None,
) -> dict[str, object]:
    claim: dict[str, object] = {
        "claim_type": "commitment",
        "content": content,
        "excerpt": excerpt,
        "locator": {"char_start": 0, "char_end": len(excerpt)},
        "relation_to_existing": "可能低于现有租金",
        "confidence": 0.4,
        "uncertainty_note": "",
    }
    if target_item_code is not None:
        claim["target_item_code"] = target_item_code
    if target_item_name is not None:
        claim["target_item_name"] = target_item_name
    if condition_label is not None:
        claim["condition_label"] = condition_label
    return claim


def _stored_claim(excerpt: str, content: str = "可谈到4200") -> dict[str, object]:
    return {
        "claim_type": "commitment",
        "content": content,
        "excerpt": excerpt,
        "locator": {
            "page": None,
            "char_start": _VERSION.index(excerpt),
            "char_end": _VERSION.index(excerpt) + len(excerpt),
        },
        "relation_to_existing": "可能低于现有租金",
        "confidence": 0.4,
        "uncertainty_note": "",
    }


def _job(
    factory: sessionmaker[Session],
    payload: dict[str, object] | None = None,
    *,
    match_version: bool = False,
) -> tuple[uuid.UUID, uuid.UUID]:
    user_id = _user(factory)
    version_id = uuid.uuid4()
    body = {"material_id": str(uuid.uuid4())}
    if payload is not None:
        body = dict(payload)
    if match_version:
        body["communication_version_id"] = str(version_id)
    job_id = _enqueue(
        factory,
        user_id,
        "extract_commitments",
        "communication_version",
        uuid.uuid4().hex,
        target_id=version_id,
        payload=body,
    )
    return version_id, job_id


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


def _mark_running(factory: sessionmaker[Session], job_id: uuid.UUID, moment: datetime) -> None:
    _touch_job(
        factory,
        job_id,
        worker_id=_WORKER,
        lease=moment + timedelta(minutes=5),
        status="running",
        started_at=moment,
        attempt=1,
    )


def _touch_job(
    factory: sessionmaker[Session],
    job_id: uuid.UUID,
    *,
    worker_id: str | None = None,
    lease: datetime | None = None,
    status: str | None = None,
    started_at: datetime | None = None,
    attempt: int | None = None,
) -> None:
    assignments: list[str] = []
    values: dict[str, object] = {"id": job_id}
    if worker_id is not None:
        assignments.append("worker_id = :worker_id")
        values["worker_id"] = worker_id
    if lease is not None:
        assignments.append("lease_expires_at = :lease")
        values["lease"] = lease
    if status is not None:
        assignments.append("status = :status")
        values["status"] = status
    if started_at is not None:
        assignments.append("started_at = :started_at")
        values["started_at"] = started_at
    if attempt is not None:
        assignments.append("attempt = :attempt")
        values["attempt"] = attempt
    with _tx(factory) as session:
        session.execute(
            text(f"UPDATE agent_jobs SET {', '.join(assignments)} WHERE id = :id"),
            values,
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


def _job_row(factory: sessionmaker[Session], job_id: uuid.UUID) -> dict[str, object]:
    session = factory()
    try:
        row = session.execute(
            text("SELECT status, error_code, result_json FROM agent_jobs WHERE id = :id"),
            {"id": job_id},
        ).mappings().one()
    finally:
        session.close()
    return dict(row)


def _result(factory: sessionmaker[Session], job_id: uuid.UUID) -> object:
    return _job_row(factory, job_id)["result_json"]
