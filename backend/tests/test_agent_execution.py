"""Lease fence, cancel, and the agent execution transaction. No business tables."""

import json
import logging
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import create_db_engine, create_session_factory
from app.modules.agent.cleanup import make_cleanup_handler
from app.modules.agent.execution import HandlerResult, execute_claimed
from app.modules.agent.jobs import (
    LEASE,
    cancel,
    claim,
    clear_handlers,
    complete,
    enqueue,
    fail,
    register_handler,
    renew_lease,
)
from app.modules.agent.llm import FAILURE_CONFIG
from app.modules.agent.schemas import Claims, MaterialCandidates
from app.modules.identity.models import User
from app.worker_main import run_agent_iteration, run_iteration
from test_cleanup_handler import FakeStorage
from _ai_auth_support import TEST_GENERATION, active_scope, authorize_job

_T0 = datetime(2026, 6, 1, 8, 0, tzinfo=timezone.utc)
_SOURCE = "现场记录：月租金4500元，可谈到4200。"


@pytest.fixture
def db() -> Iterator[tuple[sessionmaker[Session], str]]:
    engine = create_db_engine(os.environ["DATABASE_URL"])
    schema = "m11b_" + uuid.uuid4().hex[:8]
    factory = create_session_factory(engine)
    session = factory()
    try:
        session.execute(text(f'CREATE SCHEMA "{schema}"'))
        session.execute(
            text(
                f"""
                CREATE TABLE "{schema}".callback_log (
                    id uuid PRIMARY KEY,
                    job_id uuid NOT NULL,
                    note text NOT NULL
                )
                """
            )
        )
        session.commit()
    except Exception:
        session.rollback()
        session.close()
        engine.dispose()
        raise
    else:
        session.close()
    try:
        yield factory, schema
    finally:
        clear_handlers()
        cleanup = factory()
        try:
            cleanup.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            cleanup.execute(
                text(
                    """
                    DELETE FROM agent_jobs
                    WHERE user_id IN (
                        SELECT id FROM users WHERE email LIKE 'm11b-%@example.com'
                    )
                    """
                )
            )
            cleanup.execute(text("DELETE FROM users WHERE email LIKE 'm11b-%@example.com'"))
            cleanup.commit()
        except Exception:
            cleanup.rollback()
            raise
        finally:
            cleanup.close()
            engine.dispose()


def test_expired_lease_cannot_complete_fail_or_renew(db: tuple[sessionmaker[Session], str]) -> None:
    factory, _schema = db
    user_id = _user(factory)
    job_id = _add(factory, user_id, "expired")
    _guard(factory)
    with _tx(factory) as session:
        claimed = claim(session, "worker-a", ("extract_material",), _T0, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
    assert claimed is not None
    expired = _at(claimed.lease_expires_at)
    before = _read(factory, job_id)
    with _tx(factory) as session:
        assert complete(session, job_id, "worker-a", expired) is False
        assert fail(session, job_id, "worker-a", "UPSTREAM", "late", expired) is False
        assert renew_lease(session, job_id, "worker-a", expired) is False
        assert cancel(session, job_id, "worker-a", expired, "gone") is False
    assert _read(factory, job_id) == before


def test_live_lease_can_complete(db: tuple[sessionmaker[Session], str]) -> None:
    factory, _schema = db
    user_id = _user(factory)
    job_id = _add(factory, user_id, "live")
    _guard(factory)
    with _tx(factory) as session:
        claimed = claim(session, "worker-a", ("extract_material",), _T0, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
    assert claimed is not None
    with _tx(factory) as session:
        assert complete(session, job_id, "worker-a", _T0 + LEASE - timedelta(seconds=1)) is True
    row = _read(factory, job_id)
    assert row["status"] == "succeeded"
    assert row["worker_id"] is None


def test_cancel_does_not_consume_another_attempt(db: tuple[sessionmaker[Session], str]) -> None:
    factory, _schema = db
    user_id = _user(factory)
    job_id = _add(factory, user_id, "cancel")
    queued = _add(factory, user_id, "still-queued")
    _guard(factory)
    with _tx(factory) as session:
        claimed = claim(session, "worker-a", ("extract_material",), _T0, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
    assert claimed is not None and claimed.attempt == 1
    with _tx(factory) as session:
        assert cancel(session, job_id, "worker-b", _T0, "other worker") is False
        assert cancel(session, queued, "worker-a", _T0, "not running") is False
        assert cancel(session, job_id, "worker-a", _T0, "record missing") is True
    row = _read(factory, job_id)
    assert row["status"] == "cancelled"
    assert row["attempt"] == 1
    assert row["next_attempt_at"] is None
    assert row["error_code"] == "target_invalid"
    assert row["last_error"] == "record missing"
    assert _read(factory, queued)["status"] == "queued"
    assert _read(factory, queued)["attempt"] == 0
    with _tx(factory) as session:
        assert cancel(session, job_id, "worker-a", _T0, "again") is False
        assert claim(session, "worker-b", ("extract_material",), _T0, authorized_user_id=user_id, authorization_generation=TEST_GENERATION) is not None
    assert _read(factory, job_id)["status"] == "cancelled"
    assert _read(factory, queued)["status"] == "running"


def test_commit_callback_writes_model_audit_fields(
    db: tuple[sessionmaker[Session], str],
) -> None:
    factory, schema = db
    claimed = _claimed(factory, "audit-success")

    def handler(job: object, payload: object, source_text: str, renew: object) -> HandlerResult:
        return HandlerResult(
            action="success",
            output=_material(),
            model="provider-model",
            prompt_version="agent4.5",
            tokens_in=12,
            tokens_out=34,
            latency_ms=56,
        )

    status = execute_claimed(
        factory,
        claimed,
        {},
        handler,
        _writer(schema, "audit"),
        source_text=_SOURCE,
        clock=lambda: _T0,
    )
    assert status.outcome == "succeeded"
    row = _read_audit(factory, claimed.id)
    assert row == ("provider-model", "agent4.5", 12, 34, 56)


def test_nonretryable_failure_is_terminal_and_records_audit(
    db: tuple[sessionmaker[Session], str],
) -> None:
    factory, schema = db
    claimed = _claimed(factory, "audit-config")

    def handler(job: object, payload: object, source_text: str, renew: object) -> HandlerResult:
        return HandlerResult(
            action="failure",
            error_code=FAILURE_CONFIG,
            last_error=FAILURE_CONFIG,
            retryable=False,
            model="provider-model",
            prompt_version="agent4.5",
            tokens_in=None,
            tokens_out=None,
            latency_ms=9,
        )

    status = execute_claimed(
        factory,
        claimed,
        {},
        handler,
        _writer(schema, "should-not-write"),
        source_text=_SOURCE,
        clock=lambda: _T0,
    )
    assert status.outcome == "failed"
    assert _notes(factory, schema, claimed.id) == []
    row = _read(factory, claimed.id)
    assert row["status"] == "failed"
    assert row["attempt"] == 1
    assert row["error_code"] == FAILURE_CONFIG
    assert _read_audit(factory, claimed.id) == ("provider-model", "agent4.5", None, None, 9)


def test_callback_and_complete_commit_together(db: tuple[sessionmaker[Session], str]) -> None:
    factory, schema = db
    claimed = _claimed(factory, "commit")
    status = execute_claimed(
        factory,
        claimed,
        {},
        _success,
        _writer(schema, "kept"),
        source_text=_SOURCE,
        clock=lambda: _T0,
    )
    assert status.outcome == "succeeded"
    assert status.dropped == 0
    assert _notes(factory, schema, claimed.id) == ["kept"]
    assert _read(factory, claimed.id)["status"] == "succeeded"


def test_callback_failure_rolls_back_and_records_the_job_failure(
    db: tuple[sessionmaker[Session], str],
) -> None:
    factory, schema = db
    claimed = _claimed(factory, "callback-fail")

    def callback(session: Session, job: object, output: object) -> None:
        _insert(session, schema, job, "partial")
        raise RuntimeError("rejected")

    status = execute_claimed(
        factory,
        claimed,
        {},
        _success,
        callback,
        source_text=_SOURCE,
        clock=lambda: _T0,
    )
    assert status.outcome == "failed"
    assert _notes(factory, schema, claimed.id) == []
    row = _read(factory, claimed.id)
    assert row["status"] == "queued"
    assert row["attempt"] == 1
    assert row["error_code"] == "handler_error"
    assert row["last_error"] == "RuntimeError"


def test_complete_rejection_rolls_back_the_callback(db: tuple[sessionmaker[Session], str]) -> None:
    factory, schema = db
    claimed = _claimed(factory, "complete-fence")

    def callback(session: Session, job: object, output: object) -> None:
        session.execute(
            text("UPDATE agent_jobs SET worker_id = 'intruder' WHERE id = :id"),
            {"id": claimed.id},
        )
        _insert(session, schema, job, "should-roll-back")

    status = execute_claimed(
        factory,
        claimed,
        {},
        _success,
        callback,
        source_text=_SOURCE,
        clock=lambda: _T0,
    )
    assert status.outcome == "rejected"
    assert _notes(factory, schema, claimed.id) == []
    row = _read(factory, claimed.id)
    assert row["status"] == "running"
    assert row["worker_id"] == "worker-a"
    assert row["attempt"] == 1


def test_expired_worker_cannot_commit_a_result(db: tuple[sessionmaker[Session], str]) -> None:
    factory, schema = db
    claimed = _claimed(factory, "stale-result")
    status = execute_claimed(
        factory,
        claimed,
        {},
        _success,
        _writer(schema, "late"),
        source_text=_SOURCE,
        clock=lambda: _at(claimed.lease_expires_at),
    )
    assert status.outcome == "rejected"
    assert _notes(factory, schema, claimed.id) == []
    row = _read(factory, claimed.id)
    assert row["status"] == "running"
    assert row["worker_id"] == "worker-a"
    assert row["attempt"] == 1


def test_target_invalid_cancels_without_a_callback(db: tuple[sessionmaker[Session], str]) -> None:
    factory, schema = db
    claimed = _claimed(factory, "missing-target")

    def handler(job: object, payload: object, source_text: str, renew: object) -> HandlerResult:
        return HandlerResult(action="cancel", last_error="record missing")

    status = execute_claimed(
        factory,
        claimed,
        {},
        handler,
        _writer(schema, "nope"),
        source_text=_SOURCE,
        clock=lambda: _T0,
    )
    assert status.outcome == "cancelled"
    assert _notes(factory, schema, claimed.id) == []
    row = _read(factory, claimed.id)
    assert row["status"] == "cancelled"
    assert row["attempt"] == 1
    assert row["next_attempt_at"] is None
    assert row["error_code"] == "target_invalid"


def test_model_failure_does_not_call_back(db: tuple[sessionmaker[Session], str]) -> None:
    factory, schema = db
    claimed = _claimed(factory, "model-fail")

    def handler(job: object, payload: object, source_text: str, renew: object) -> HandlerResult:
        return HandlerResult(action="failure", error_code="schema", last_error="invalid")

    status = execute_claimed(
        factory,
        claimed,
        {},
        handler,
        _writer(schema, "nope"),
        source_text=_SOURCE,
        clock=lambda: _T0,
    )
    assert status.outcome == "failed"
    assert _notes(factory, schema, claimed.id) == []
    row = _read(factory, claimed.id)
    assert row["status"] == "queued"
    assert row["error_code"] == "schema"


def test_renewal_success_extends_the_lease_before_commit(db: tuple[sessionmaker[Session], str]) -> None:
    factory, schema = db
    claimed = _claimed(factory, "renew-ok")
    due = _T0 + timedelta(minutes=2)
    seen: dict[str, object] = {}

    def handler(job: object, payload: object, source_text: str, renew: object) -> HandlerResult:
        assert renew() is True
        seen["lease"] = _read(factory, claimed.id)["lease_expires_at"]
        return _success(job, payload, source_text, renew)

    status = execute_claimed(
        factory,
        claimed,
        {},
        handler,
        _writer(schema, "after-renew"),
        source_text=_SOURCE,
        clock=lambda: due,
    )
    assert status.outcome == "succeeded"
    assert _at(seen["lease"]) == due + LEASE
    assert _notes(factory, schema, claimed.id) == ["after-renew"]
    assert _read(factory, claimed.id)["status"] == "succeeded"


def test_renewal_failure_skips_the_callback(db: tuple[sessionmaker[Session], str]) -> None:
    factory, schema = db
    claimed = _claimed(factory, "renew-lost")

    def handler(job: object, payload: object, source_text: str, renew: object) -> HandlerResult:
        assert renew() is False
        return _success(job, payload, source_text, renew)

    status = execute_claimed(
        factory,
        claimed,
        {},
        handler,
        _writer(schema, "should-not"),
        source_text=_SOURCE,
        clock=lambda: _at(claimed.lease_expires_at),
    )
    assert status.outcome == "rejected"
    assert _notes(factory, schema, claimed.id) == []
    row = _read(factory, claimed.id)
    assert row["status"] == "running"
    assert _at(row["lease_expires_at"]) == _T0 + LEASE
    assert row["worker_id"] == "worker-a"


def test_execution_drops_unlocated_excerpts_before_the_callback(
    db: tuple[sessionmaker[Session], str],
) -> None:
    factory, schema = db
    claimed = _claimed(factory, "filter")
    seen: dict[str, object] = {}

    def handler(job: object, payload: object, source_text: str, renew: object) -> HandlerResult:
        return HandlerResult(
            action="success",
            output=Claims.model_validate(
                {
                    "claims": [
                        _claim("可谈到4200"),
                        _claim("业主同意免租三个月"),
                    ]
                }
            ),
        )

    def callback(session: Session, job: object, output: object) -> None:
        assert isinstance(output, Claims)
        seen["excerpts"] = [item.excerpt for item in output.claims]
        _insert(session, schema, job, "filtered")

    status = execute_claimed(
        factory,
        claimed,
        {},
        handler,
        callback,
        source_text=_SOURCE,
        clock=lambda: _T0,
    )
    assert status.outcome == "succeeded"
    assert status.dropped == 1
    assert seen["excerpts"] == ["可谈到4200"]
    assert _notes(factory, schema, claimed.id) == ["filtered"]


def test_run_agent_iteration_claims_then_completes(db: tuple[sessionmaker[Session], str]) -> None:
    factory, schema = db
    user_id = _user(factory)
    with _tx(factory) as session:
        result = enqueue(
            session,
            task_type="extract_material",
            target_type="material",
            target_id=uuid.uuid4(),
            user_id=user_id,
            enqueue_key="iteration",
            payload={"material_id": "m-1"},
        )
        authorize_job(session, result.id, user_id)
    _guard(factory)
    register_handler("extract_material", _success)
    status = run_agent_iteration(
        factory,
        "worker-a",
        _T0,
        source_text=_SOURCE,
        callback=_writer(schema, "iteration"),
        clock=lambda: _T0,
        authorized_user_id=user_id,
        authorization_generation=TEST_GENERATION,
    )
    assert status is not None
    assert status.outcome == "succeeded"
    row = _read(factory, result.id)
    assert row["status"] == "succeeded"
    assert row["attempt"] == 1
    assert _notes(factory, schema, result.id) == ["iteration"]


def test_default_clock_rejects_success_after_the_lease_expires(
    db: tuple[sessionmaker[Session], str],
) -> None:
    factory, schema = db
    job_id = _enqueue_for_iteration(factory, "default-success")
    user_id, generation = active_scope(factory, ("extract_material",))
    assert generation == TEST_GENERATION
    register_handler("extract_material", _expire_then(factory, _success_result))
    status = run_agent_iteration(
        factory,
        "worker-a",
        _T0,
        source_text=_SOURCE,
        callback=_writer(schema, "late-success"),
        authorized_user_id=user_id,
        authorization_generation=TEST_GENERATION,
    )
    assert status is not None
    assert status.outcome == "rejected"
    assert _notes(factory, schema, job_id) == []
    row = _read(factory, job_id)
    assert row["status"] == "running"
    assert row["worker_id"] == "worker-a"
    assert row["attempt"] == 1
    assert _at(row["started_at"]) == _T0
    assert _at(row["lease_expires_at"]) == _T0 + timedelta(minutes=1)


def test_default_clock_rejects_failure_after_the_lease_expires(
    db: tuple[sessionmaker[Session], str],
) -> None:
    factory, schema = db
    job_id = _enqueue_for_iteration(factory, "default-failure")
    user_id, generation = active_scope(factory, ("extract_material",))
    assert generation == TEST_GENERATION
    register_handler(
        "extract_material",
        _expire_then(factory, lambda: HandlerResult(action="failure", error_code="schema", last_error="invalid")),
    )
    status = run_agent_iteration(
        factory,
        "worker-a",
        _T0,
        source_text=_SOURCE,
        callback=_writer(schema, "late-failure"),
        authorized_user_id=user_id,
        authorization_generation=TEST_GENERATION,
    )
    assert status is not None
    assert status.outcome == "rejected"
    assert _notes(factory, schema, job_id) == []
    row = _read(factory, job_id)
    assert row["status"] == "running"
    assert row["error_code"] is None
    assert row["next_attempt_at"] is None
    assert row["attempt"] == 1


def test_default_clock_rejects_cancel_after_the_lease_expires(
    db: tuple[sessionmaker[Session], str],
) -> None:
    factory, schema = db
    job_id = _enqueue_for_iteration(factory, "default-cancel")
    user_id, generation = active_scope(factory, ("extract_material",))
    assert generation == TEST_GENERATION
    register_handler(
        "extract_material",
        _expire_then(factory, lambda: HandlerResult(action="cancel", last_error="record missing")),
    )
    status = run_agent_iteration(
        factory,
        "worker-a",
        _T0,
        source_text=_SOURCE,
        callback=_writer(schema, "late-cancel"),
        authorized_user_id=user_id,
        authorization_generation=TEST_GENERATION,
    )
    assert status is not None
    assert status.outcome == "rejected"
    assert _notes(factory, schema, job_id) == []
    row = _read(factory, job_id)
    assert row["status"] == "running"
    assert row["error_code"] is None
    assert row["attempt"] == 1
    assert row["finished_at"] is None


def test_cleanup_iteration_still_completes_without_renewal(db: tuple[sessionmaker[Session], str]) -> None:
    factory, _schema = db
    user_id = _user(factory)
    job_id = _add(factory, user_id, "cleanup", task_type="cleanup_material_file")
    _guard(factory)
    storage = FakeStorage()
    register_handler("cleanup_material_file", make_cleanup_handler(storage))
    run_iteration(factory, "worker-a", _T0)
    assert storage.deleted == []
    row = _read(factory, job_id)
    assert row["status"] == "succeeded"
    assert row["worker_id"] is None


def test_execution_audit_records_evidence_and_persistence_counts(
    db: tuple[sessionmaker[Session], str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    factory, _schema = db
    claimed = _claimed(factory, "observability")
    good = _material().candidates[0]
    bad = good.model_copy(update={"excerpt": "业主同意免租三个月"})
    output = MaterialCandidates(candidates=[good, bad])

    def handler(job: object, payload: object, source_text: str, renew: object) -> HandlerResult:
        return HandlerResult(
            action="success",
            output=output,
            evidence_text=_SOURCE,
            model="provider-model",
            prompt_version="agent4.5",
            tokens_in=3,
            tokens_out=4,
            latency_ms=5,
            finish_reason="stop",
            raw_candidate_count=2,
            schema_candidate_count=2,
        )

    def callback(session: Session, job: object, filtered: object) -> object:
        return SimpleNamespace(created=1)

    with caplog.at_level(logging.INFO, logger="rentmate.agent.execution"):
        status = execute_claimed(
            factory,
            claimed,
            {},
            handler,
            callback,
            source_text=_SOURCE,
            clock=lambda: _T0,
        )

    assert status.outcome == "succeeded"
    assert status.dropped == 1
    assert status.persisted_count == 1
    log_line = next(
        item.getMessage()
        for item in caplog.records
        if item.getMessage().startswith("agent_audit ")
    )
    payload = json.loads(log_line[len("agent_audit ") :])
    assert payload["raw_candidate_count"] == 2
    assert payload["schema_candidate_count"] == 2
    assert payload["evidence_input_count"] == 2
    assert payload["evidence_kept_count"] == 1
    assert payload["evidence_dropped"] == 1
    assert payload["persisted_count"] == 1
    assert payload["finish_reason"] == "stop"


def _success(job: object, payload: object, source_text: str, renew: object) -> HandlerResult:
    return _success_result()


def _success_result() -> HandlerResult:
    return HandlerResult(action="success", output=_material())


def _enqueue_for_iteration(factory: sessionmaker[Session], key: str) -> uuid.UUID:
    user_id = _user(factory)
    job_id = _add(factory, user_id, key)
    _guard(factory)
    return job_id


def _expire_then(factory: sessionmaker[Session], build):
    """Move the lease to one minute after claim time, which real UTC is past."""

    def handler(job: object, payload: object, source_text: str, renew: object) -> HandlerResult:
        job_id = job.id  # type: ignore[attr-defined]
        session = factory()
        try:
            session.execute(
                text(
                    """
                    UPDATE agent_jobs
                    SET lease_expires_at = :lease
                    WHERE id = :id AND worker_id = 'worker-a' AND status = 'running'
                    """
                ),
                {"id": job_id, "lease": _T0 + timedelta(minutes=1)},
            )
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
        return build()

    return handler


def _material() -> MaterialCandidates:
    return MaterialCandidates.model_validate(
        {
            "candidates": [
                {
                    "target_item_code": "rent_monthly",
                    "name": "月租金",
                    "category": "cost",
                    "nature": "fact",
                    "value": {"text": "4500元/月", "number": 4500, "unit": "元/月"},
                    "excerpt": "月租金4500元",
                    "locator": {},
                    "relation_to_existing": "new",
                    "confidence": 0.8,
                    "uncertainty_note": "",
                }
            ]
        }
    )


def _claim(excerpt: str) -> dict[str, object]:
    return {
        "claim_type": "condition",
        "content": excerpt,
        "excerpt": excerpt,
        "locator": {},
        "relation_to_existing": "uncertain",
        "confidence": 0.2,
        "uncertainty_note": "",
    }


def _writer(schema: str, note: str):
    def callback(session: Session, job: object, output: object) -> None:
        _insert(session, schema, job, note)

    return callback


def _insert(session: Session, schema: str, job: object, note: str) -> None:
    job_id = job.id  # type: ignore[attr-defined]
    session.execute(
        text(
            f"""
            INSERT INTO "{schema}".callback_log (id, job_id, note)
            VALUES (:id, :job_id, :note)
            """
        ),
        {"id": uuid.uuid4(), "job_id": job_id, "note": note},
    )


def _claimed(factory: sessionmaker[Session], key: str):
    user_id = _user(factory)
    _add(factory, user_id, key)
    _guard(factory)
    with _tx(factory) as session:
        claimed = claim(session, "worker-a", ("extract_material",), _T0, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
    assert claimed is not None
    return claimed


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


def _user(factory: sessionmaker[Session]) -> uuid.UUID:
    user_id = uuid.uuid4()
    with _tx(factory) as session:
        session.add(
            User(
                id=user_id,
                email=f"m11b-{user_id.hex}@example.com",
                password_hash="not-used",
                display_name="queue",
                role="user",
                status="active",
            )
        )
    return user_id


def _add(
    factory: sessionmaker[Session],
    user_id: uuid.UUID,
    key: str,
    task_type: str = "extract_material",
) -> uuid.UUID:
    target_type = "material"
    with _tx(factory) as session:
        result = enqueue(
            session,
            task_type=task_type,
            target_type=target_type,
            target_id=uuid.uuid4(),
            user_id=user_id,
            enqueue_key=key,
            payload={},
        )
        if task_type != "cleanup_material_file":
            authorize_job(session, result.id, user_id)
    return result.id


def _guard(factory: sessionmaker[Session]) -> None:
    session = factory()
    try:
        foreign = session.execute(
            text(
                """
                SELECT count(*)
                FROM agent_jobs
                WHERE status IN ('queued', 'running')
                  AND user_id NOT IN (
                    SELECT id FROM users WHERE email LIKE 'm11b-%@example.com'
                  )
                """
            )
        ).scalar_one()
    finally:
        session.close()
    assert foreign == 0


def _read_audit(factory: sessionmaker[Session], job_id: uuid.UUID) -> tuple:
    session = factory()
    try:
        return tuple(
            session.execute(
                text(
                    "SELECT model, prompt_version, tokens_in, tokens_out, latency_ms "
                    "FROM agent_jobs WHERE id = :id"
                ),
                {"id": job_id},
            ).one()
        )
    finally:
        session.close()


def _read(factory: sessionmaker[Session], job_id: uuid.UUID) -> dict[str, object]:
    session = factory()
    try:
        row = (
            session.execute(
                text(
                    """
                    SELECT status, attempt, worker_id, lease_expires_at, next_attempt_at,
                           started_at, finished_at, error_code, last_error
                    FROM agent_jobs
                    WHERE id = :id
                    """
                ),
                {"id": job_id},
            )
            .mappings()
            .one()
        )
    finally:
        session.close()
    return dict(row)


def _notes(factory: sessionmaker[Session], schema: str, job_id: uuid.UUID) -> list[str]:
    session = factory()
    try:
        rows = session.execute(
            text(f'SELECT note FROM "{schema}".callback_log WHERE job_id = :id ORDER BY note'),
            {"id": job_id},
        ).scalars()
        return list(rows)
    finally:
        session.close()


def _at(value: object) -> datetime:
    assert isinstance(value, datetime)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
