"""extract_material handler. The model is a fake. No network client is used."""

import os
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.core.settings import Settings
from app.db.maintenance import allow_history_maintenance
from app.db.session import create_db_engine, create_session_factory
from app.modules.agent.extract import mark_terminal_extraction_failure, persist_extracted_candidates
from app.modules.agent.budget import PostgresJobCallBudget
from app.modules.agent.gateway import AgentGateway, FakeMaterialModel
from app.modules.agent.jobs import enqueue
from app.modules.agent.llm import (
    FAILURE_BUDGET,
    FAILURE_CONFIG,
    FAILURE_FORBIDDEN,
    FAILURE_SCHEMA,
    FAILURE_SERVER,
    FAILURE_UNAUTHORIZED,
    AgentContext,
    ModelCallError,
    ModelOutput,
)
from app.modules.archive.item_models import InformationItem
from app.modules.archive.models import Material, MaterialLink
from app.modules.identity.models import User
from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property
from app.shared.errors import AppError
from _ai_auth_support import active_scope, active_scope_or_none, authorize_job
from app.worker_main import register_extract_material_handler, run_agent_iteration, run_extract_iteration

_PREFIX = "m11e-"
_TEXT = "材料里写月租金4500元，押金一个月"


@pytest.fixture
def db() -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(os.environ["DATABASE_URL"])
    factory = create_session_factory(engine)
    _purge(factory)
    try:
        yield factory
    finally:
        _purge(factory)
        engine.dispose()


def test_extract_persists_pending_material_assertion(db: sessionmaker[Session]) -> None:
    material_id, prop_id, _job_id = _world(db)
    model = _model([{"candidates": [_candidate()]}])
    status = _run(db, model)
    assert status is not None and status.outcome == "succeeded"
    assert isinstance(model, _RecordingModel)
    assert _TEXT in model.texts[0]
    assert "prompt_version:" in model.texts[0]
    assert "信息项目录" in model.texts[0]
    assert "房源已有值" in model.texts[0]
    rows = _assertions(db, material_id)
    assert len(rows) == 1
    assert rows[0]["confirm_status"] == "pending"
    assert rows[0]["source_type"] == "material"
    assert rows[0]["origin_claim_id"] is None
    assert rows[0]["property_id"] == prop_id
    assert rows[0]["excerpt"] == "月租金4500元"


def test_minimal_schema_output_persists(db: sessionmaker[Session]) -> None:
    material_id, _prop_id, _job_id = _world(db)
    candidate = _candidate()
    candidate["value"] = {"number": 4500}
    candidate["locator"] = {}
    model = _model([{"candidates": [candidate]}])

    status = _run(db, model)

    assert status is not None and status.outcome == "succeeded"
    rows = _assertions(db, material_id)
    assert len(rows) == 1
    assert rows[0]["item_code"] == "rent_monthly"
    assert rows[0]["value_num"] == 4500
    assert rows[0]["value_text"] is None
    assert rows[0]["unit"] is None
    assert rows[0]["condition_label"] is None
    assert rows[0]["locator"] == {
        "page": None,
        "char_start": None,
        "char_end": None,
    }


def test_full_schema_output_persists(db: sessionmaker[Session]) -> None:
    material_id, _prop_id, _job_id = _world(db)
    candidate = _candidate()
    candidate["condition_label"] = "月付"
    model = _model([{"candidates": [candidate]}])

    status = _run(db, model)

    assert status is not None and status.outcome == "succeeded"
    rows = _assertions(db, material_id)
    assert len(rows) == 1
    assert rows[0]["item_code"] == "rent_monthly"
    assert rows[0]["value_num"] == 4500
    assert rows[0]["unit"] == "元/月"
    assert rows[0]["condition_label"] == "月付"
    assert rows[0]["excerpt"] == "月租金4500元"
    assert rows[0]["locator"] == {"page": 1, "char_start": 0, "char_end": 8}


def test_text_only_schema_output_persists(db: sessionmaker[Session]) -> None:
    material_id, _prop_id, _job_id = _world(db)
    candidate = _candidate(code="deposit_amount", excerpt="押金一个月")
    candidate["name"] = "押金"
    candidate["value"] = {"text": "一个月"}
    candidate["locator"] = {}
    model = _model([{"candidates": [candidate]}])

    status = _run(db, model)

    assert status is not None and status.outcome == "succeeded"
    rows = _assertions(db, material_id)
    assert len(rows) == 1
    assert rows[0]["value_text"] == "一个月"
    assert rows[0]["value_num"] is None


def test_max_length_schema_output_persists(db: sessionmaker[Session]) -> None:
    material_id, _prop_id, _job_id = _world(db)
    candidate = _candidate()
    candidate.update(
        target_item_code="c" * 64,
        name="n" * 120,
        category="c" * 32,
        nature="n" * 32,
        condition_label="条" * 200,
    )
    candidate["value"] = {"number": 4500, "unit": "u" * 16}
    model = _model([{"candidates": [candidate]}])

    status = _run(db, model)

    assert status is not None and status.outcome == "succeeded"
    rows = _assertions(db, material_id)
    assert len(rows) == 1
    assert len(rows[0]["item_code"]) == 64
    assert len(rows[0]["name"]) == 120
    assert len(rows[0]["category"]) == 32
    assert len(rows[0]["nature"]) == 32
    assert len(rows[0]["condition_label"]) == 200
    assert len(rows[0]["unit"]) == 16


def test_schema_invalid_candidate_is_not_persisted(
    db: sessionmaker[Session],
) -> None:
    material_id, _prop_id, job_id = _world(db)
    candidate = _candidate()
    candidate["value"] = {}
    model = _model(
        [
            {"candidates": [candidate]},
            {"candidates": [candidate]},
        ]
    )

    status = _run(db, model)

    assert status is not None and status.outcome == "failed"
    job = _job(db, job_id)
    assert job["status"] == "queued"
    assert job["error_code"] == FAILURE_SCHEMA
    assert _assertions(db, material_id) == []
    assert _material(db, material_id)["parse_status"] == "parsed"


def test_prompt_contains_catalog_and_existing_values(db: sessionmaker[Session]) -> None:
    _material_id, prop_id, _job_id = _world(db)
    _seed_item(db, prop_id)
    model = _model([{"candidates": []}])

    status = _run(db, model)

    assert status is not None and status.outcome == "succeeded"
    text = model.texts[0]
    assert _TEXT in text
    assert "prompt_version:" in text
    assert "信息项目录" in text
    assert "payment_terms" in text
    assert "押一付三" in text
    assert "房源已有值" in text
    assert "confirm_status=pending" in text


def test_empty_property_prompt_contains_formal_catalog(db: sessionmaker[Session]) -> None:
    _material_id, _prop_id, _job_id = _world(db)
    model = _model([{"candidates": []}])

    status = _run(db, model)

    assert status is not None and status.outcome == "succeeded"
    text = model.texts[0]
    assert "item_code=rent_monthly" in text
    assert "item_code=payment_terms" in text


def test_new_code_is_allowed_for_catalog_miss(db: sessionmaker[Session]) -> None:
    material_id, _prop_id, _job_id = _world(db)
    candidate = _candidate(excerpt="押金一个月", code="new")
    candidate["name"] = "押金"
    candidate["value"] = {"text": "一个月"}
    model = _model([{"candidates": [candidate]}])

    status = _run(db, model)

    assert status is not None and status.outcome == "succeeded"
    rows = _assertions(db, material_id)
    assert len(rows) == 1
    assert rows[0]["item_code"] == "new"


def test_prompt_and_catalog_text_are_not_evidence(db: sessionmaker[Session]) -> None:
    material_id, prop_id, _job_id = _world(db)
    _seed_item(db, prop_id)
    model = _model([{"candidates": [_candidate(excerpt="押一付三")]}])

    status = _run(db, model)

    assert status is not None and status.outcome == "succeeded" and status.dropped == 1
    assert _assertions(db, material_id) == []


def test_empty_candidates_succeed_without_items(db: sessionmaker[Session]) -> None:
    material_id, _prop_id, job_id = _world(db)
    model = _model([{"candidates": []}])
    status = _run(db, model)
    assert status is not None and status.outcome == "succeeded" and status.dropped == 0
    assert _TEXT in model.texts[0]
    assert _assertions(db, material_id) == []
    assert _job(db, job_id)["status"] == "succeeded"


def test_schema_repair_keeps_the_second_payload(db: sessionmaker[Session]) -> None:
    material_id, _prop_id, _job_id = _world(db)
    model = _model([{"candidates": [{"nope": True}]}, {"candidates": [_candidate()]}])
    status = _run(db, model)
    assert status is not None and status.outcome == "succeeded"
    assert len(model.inner.calls) == 2
    assert model.inner.calls[0][0] is None
    assert model.inner.calls[1][0] is not None
    assert len(_assertions(db, material_id)) == 1


def test_partial_evidence_drop_saves_the_rest(db: sessionmaker[Session]) -> None:
    material_id, _prop_id, _job_id = _world(db)
    model = _model([{"candidates": [_candidate(), _candidate(excerpt="不在正文里", code="deposit")]}])
    status = _run(db, model)
    assert status is not None and status.outcome == "succeeded" and status.dropped == 1
    rows = _assertions(db, material_id)
    assert [row["excerpt"] for row in rows] == ["月租金4500元"]


def test_repeat_extract_does_not_duplicate_the_assertion(db: sessionmaker[Session]) -> None:
    material_id, _prop_id, first_job = _world(db)
    model = _model([{"candidates": [_candidate()]}, {"candidates": [_candidate()]}])
    assert _run(db, model).outcome == "succeeded"  # type: ignore[union-attr]
    # W3-A: the first job must be terminal before a second active job can be
    # created for the same material.
    second_job = _enqueue(db, material_id, "again")
    assert _run(db, model).outcome == "succeeded"  # type: ignore[union-attr]
    rows = _assertions(db, material_id)
    assert len(rows) == 1
    assert rows[0]["agent_job_id"] == first_job
    assert _job(db, second_job)["status"] == "succeeded"


def test_missing_material_id_uses_the_job_target(db: sessionmaker[Session]) -> None:
    material_id, prop_id, _job_id = _world(db, payload={})
    model = _model([{"candidates": [_candidate()]}])
    assert _run(db, model).outcome == "succeeded"  # type: ignore[union-attr]
    assert _assertions(db, material_id)[0]["property_id"] == prop_id


@pytest.mark.parametrize(
    ("setup", "payload"),
    [
        ("missing", None),
        ("deleted", None),
        ("pending", None),
        ("empty", None),
        ("blank", None),
        ("unlinked", None),
        ("multi", None),
        ("mismatch", "mismatch"),
    ],
)
def test_invalid_target_cancels_without_calling_the_model(
    db: sessionmaker[Session],
    setup: str,
    payload: str | None,
) -> None:
    material_id, job_id = _invalid(db, setup, payload)
    model = _model([{"candidates": [_candidate()]}])
    status = _run(db, model)
    assert status is not None and status.outcome == "cancelled"
    assert model.texts == []
    row = _job(db, job_id)
    assert row["status"] == "cancelled"
    assert row["error_code"] == "target_invalid"
    assert _assertions(db, material_id) == []
    if setup != "missing":
        assert _material(db, material_id)["parse_status"] != "extraction_failed"


def test_selected_property_is_used_by_handler_and_callback(db: sessionmaker[Session]) -> None:
    material_id, prop_id, job_id = _world(db)
    with _tx(db) as session:
        session.execute(
            text("UPDATE agent_jobs SET payload = :payload WHERE id = :id"),
            {
                "id": job_id,
                "payload": '{"material_id": "%s", "property_id": "%s"}'
                % (material_id, prop_id),
            },
        )
    model = _model([{"candidates": [_candidate()]}])
    status = _run(db, model)
    assert status is not None and status.outcome == "succeeded"
    rows = _assertions(db, material_id)
    assert len(rows) == 1
    assert rows[0]["property_id"] == prop_id


def test_retryable_failure_does_not_mark_the_material(db: sessionmaker[Session]) -> None:
    material_id, _prop_id, job_id = _world(db)
    model = _model([ModelCallError(FAILURE_SERVER)])
    status = _run(db, model)
    assert status is not None and status.outcome == "failed"
    assert _TEXT in model.texts[0]
    assert _job(db, job_id)["status"] == "queued"
    stored = _material(db, material_id)
    assert stored["parse_status"] == "parsed"
    assert stored["parsed_text"] == _TEXT
    assert _assertions(db, material_id) == []


def test_handler_writes_job_audit_metadata(db: sessionmaker[Session]) -> None:
    material_id, _prop_id, job_id = _world(db)

    class _UsageModel:
        def complete(self, context: AgentContext, *, repair_error, timeout_seconds):
            return ModelOutput(
                {"candidates": [_candidate()]},
                model="provider-model",
                tokens_in=5,
                tokens_out=6,
            )

    status = _run(db, _UsageModel())
    assert status is not None and status.outcome == "succeeded"
    model_name, prompt_version, tokens_in, tokens_out, latency_ms = _job_audit(
        db, job_id
    )
    assert (model_name, prompt_version, tokens_in, tokens_out) == (
        "provider-model",
        "agent4.5",
        5,
        6,
    )
    assert latency_ms is not None and latency_ms >= 0
    assert _assertions(db, material_id)


def test_truncated_output_is_terminal_and_records_usage_and_detail(
    db: sessionmaker[Session],
) -> None:
    material_id, _prop_id, job_id = _world(db)
    model = _model(
        [
            ModelCallError(
                FAILURE_SCHEMA,
                tokens_in=1245,
                tokens_out=2048,
                latency_ms=7000,
                truncated=True,
                empty_content=True,
                finish_reason="length",
            )
        ]
    )

    status = _run(db, model)

    assert status is not None and status.outcome == "failed"
    job = _job(db, job_id)
    assert job["status"] == "failed"
    assert job["error_code"] == FAILURE_SCHEMA
    assert job["last_error"] == "output_truncated"
    assert _job_audit(db, job_id) == ("fake", "agent4.5", 1245, 2048, 7000)
    assert _material(db, material_id)["parse_status"] == "extraction_failed"
    assert _assertions(db, material_id) == []


def test_empty_content_failure_records_detail_and_usage(
    db: sessionmaker[Session],
) -> None:
    _material_id, _prop_id, job_id = _world(db)
    model = _model(
        [
            ModelCallError(
                FAILURE_SCHEMA,
                tokens_in=10,
                tokens_out=0,
                latency_ms=25,
                empty_content=True,
                finish_reason="stop",
            ),
            ModelCallError(
                FAILURE_SCHEMA,
                tokens_in=12,
                tokens_out=4,
                latency_ms=30,
                empty_content=True,
                finish_reason="stop",
            ),
        ]
    )

    status = _run(db, model)

    assert status is not None and status.outcome == "failed"
    job = _job(db, job_id)
    assert job["status"] == "queued"
    assert job["error_code"] == FAILURE_SCHEMA
    assert job["last_error"] == "empty_content"
    assert _job_audit(db, job_id) == ("fake", "agent4.5", 22, 4, 55)


def test_invalid_json_failure_keeps_usage_and_generic_detail(
    db: sessionmaker[Session],
) -> None:
    _material_id, _prop_id, job_id = _world(db)
    model = _model(
        [
            ModelCallError(
                FAILURE_SCHEMA,
                tokens_in=7,
                tokens_out=9,
                latency_ms=30,
                finish_reason="stop",
            ),
            ModelCallError(
                FAILURE_SCHEMA,
                tokens_in=11,
                tokens_out=13,
                latency_ms=40,
                finish_reason="stop",
            ),
        ]
    )

    status = _run(db, model)

    assert status is not None and status.outcome == "failed"
    job = _job(db, job_id)
    assert job["status"] == "queued"
    assert job["error_code"] == FAILURE_SCHEMA
    assert job["last_error"] == FAILURE_SCHEMA
    assert _job_audit(db, job_id) == ("fake", "agent4.5", 18, 22, 70)


def test_pre_call_config_failure_leaves_audit_unknown(
    db: sessionmaker[Session],
) -> None:
    _material_id, _prop_id, job_id = _world(db)
    model = _model([ModelCallError(FAILURE_CONFIG)])

    status = _run(db, model)

    assert status is not None and status.outcome == "failed"
    job = _job(db, job_id)
    assert job["status"] == "failed"
    assert job["error_code"] == FAILURE_CONFIG
    assert job["last_error"] == FAILURE_CONFIG
    assert _job_audit(db, job_id) == ("fake", "agent4.5", None, None, None)


@pytest.mark.parametrize(
    "code",
    [FAILURE_CONFIG, FAILURE_UNAUTHORIZED, FAILURE_FORBIDDEN],
)
def test_permanent_model_failure_is_terminal_on_the_first_attempt(
    db: sessionmaker[Session], code: str
) -> None:
    material_id, _prop_id, job_id = _world(db)
    model = _model([ModelCallError(code)])
    status = _run(db, model)
    assert status is not None and status.outcome == "failed"
    row = _job(db, job_id)
    assert row["status"] == "failed"
    assert row["attempt"] == 1
    assert row["error_code"] == code
    assert _material(db, material_id)["parse_status"] == "extraction_failed"
    assert len(model.texts) == 1


def test_terminal_failure_marks_extraction_failed_with_the_job(db: sessionmaker[Session]) -> None:
    material_id, _prop_id, job_id = _world(db)
    _attempts(db, job_id, 1)
    model = _model([ModelCallError(FAILURE_SERVER)])
    moment = datetime.now(timezone.utc)
    status = _run(db, model, moment)
    assert status is not None and status.outcome == "failed"
    assert _job(db, job_id)["status"] == "failed"
    stored = _material(db, material_id)
    assert stored["parse_status"] == "extraction_failed"
    assert stored["parsed_text"] == _TEXT


def test_model_call_budget_persists_across_attempts(
    db: sessionmaker[Session],
) -> None:
    material_id, _prop_id, job_id = _world(db)
    model = _model([ModelCallError(FAILURE_SERVER)])

    first = _run(db, model, max_calls=1)
    assert first is not None and first.outcome == "failed"
    row = _job(db, job_id)
    assert row["status"] == "queued"
    assert len(model.inner.calls) == 1

    second = _run(db, model, row["next_attempt_at"], max_calls=1)
    assert second is not None and second.outcome == "failed"
    final = _job(db, job_id)
    assert final["status"] == "failed"
    assert final["error_code"] == FAILURE_BUDGET
    assert final["last_error"] == FAILURE_BUDGET
    assert len(model.inner.calls) == 1
    assert _material(db, material_id)["parse_status"] == "extraction_failed"
    assert _job_payload(db, job_id)["_model_calls"] == 1


def test_third_attempt_marks_extraction_failed(db: sessionmaker[Session]) -> None:
    material_id, _prop_id, job_id = _world(db)
    model = _model([ModelCallError(FAILURE_SERVER) for _ in range(3)])
    moment = datetime.now(timezone.utc)
    status = None
    for _ in range(3):
        status = _run(db, model, moment)
        row = _job(db, job_id)
        if row["status"] == "queued":
            moment = row["next_attempt_at"]
    assert status is not None and status.outcome == "failed"
    assert _job(db, job_id)["status"] == "failed"
    stored = _material(db, material_id)
    assert stored["parse_status"] == "extraction_failed"
    assert stored["parsed_text"] == _TEXT


def test_reaper_marks_extraction_failed_with_the_job(db: sessionmaker[Session]) -> None:
    material_id, _prop_id, job_id = _world(db)
    with _tx(db) as session:
        session.execute(
            text(
                "UPDATE agent_jobs SET status='running', attempt=1, max_attempts=1, "
                "worker_id='stale-worker', started_at=now(), "
                "lease_expires_at=now() - interval '1 minute' WHERE id=:id"
            ),
            {"id": job_id},
        )
    model = _model([])
    # run_extract_iteration reaps its own task type and invokes the same
    # terminal callback used by the normal failure path.
    assert _run(db, model) is None
    assert _job(db, job_id)["status"] == "failed"
    stored = _material(db, material_id)
    assert stored["parse_status"] == "extraction_failed"
    assert stored["parsed_text"] == _TEXT

    # Repeated reclaim is idempotent: no row is reaped and no duplicate write.
    assert _run(db, model) is None
    assert _job(db, job_id)["status"] == "failed"
    assert _material(db, material_id)["parse_status"] == "extraction_failed"


def test_reaper_callback_failure_rolls_back_the_reap(db: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch) -> None:
    material_id, _prop_id, job_id = _world(db)
    with _tx(db) as session:
        session.execute(
            text(
                "UPDATE agent_jobs SET status='running', attempt=1, max_attempts=1, "
                "worker_id='stale-worker', started_at=now(), "
                "lease_expires_at=now() - interval '1 minute' WHERE id=:id"
            ),
            {"id": job_id},
        )

    def boom(_db: object, _material_id: object, _job_id: object) -> None:
        raise AppError("STATE_ILLEGAL", "callback failed")

    monkeypatch.setattr("app.modules.agent.extract.mark_extraction_failed", boom)
    with pytest.raises(AppError):
        _run(db, _model([]))
    assert _job(db, job_id)["status"] == "running"
    assert _material(db, material_id)["parse_status"] == "parsed"


def test_callback_failure_rolls_back_items_and_does_not_mark_early(
    db: sessionmaker[Session],
) -> None:
    material_id, _prop_id, job_id = _world(db)
    model = _model([{"candidates": [_candidate()]}])

    def explode(session: Session, job: object, output: object) -> None:
        persist_extracted_candidates(session, job, output)  # type: ignore[arg-type]
        raise RuntimeError("stop")

    _bind(db, model)
    moment = datetime.now(timezone.utc)
    owner_id, generation = active_scope(db, ("extract_material",))
    status = run_agent_iteration(
        db,
        "worker-extract",
        moment,
        source_text="",
        callback=explode,
        clock=lambda: moment,
        on_terminal_failure=mark_terminal_extraction_failure,
        task_types=("extract_material",),
        authorized_user_id=owner_id,
        authorization_generation=generation,
    )
    assert status is not None and status.outcome == "failed"
    assert _assertions(db, material_id) == []
    assert _material(db, material_id)["parse_status"] == "parsed"
    assert _job(db, job_id)["status"] == "queued"


def test_terminal_mark_failure_rolls_back_the_job(db: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch) -> None:
    material_id, _prop_id, job_id = _world(db)
    _attempts(db, job_id, 1)

    def boom(_db: object, _material_id: object, _job_id: object) -> None:
        raise AppError("STATE_ILLEGAL", "当前状态不允许该操作")

    monkeypatch.setattr("app.modules.agent.extract.mark_extraction_failed", boom)
    model = _model([ModelCallError(FAILURE_SERVER)])
    status = _run(db, model)
    assert status is not None and status.outcome == "rejected"
    assert _job(db, job_id)["status"] == "running"
    assert _material(db, material_id)["parse_status"] == "parsed"
    assert _material(db, material_id)["parsed_text"] == _TEXT


def test_expired_worker_does_not_persist(db: sessionmaker[Session]) -> None:
    material_id, _prop_id, job_id = _world(db)
    moment = datetime.now(timezone.utc)
    model = _ExpireModel([{"candidates": [_candidate()]}], db, job_id, moment)
    status = _run(db, model, moment)
    assert status is not None and status.outcome == "rejected"
    assert _assertions(db, material_id) == []
    assert _material(db, material_id)["parse_status"] == "parsed"
    row = _job(db, job_id)
    assert row["status"] == "running"
    assert row["error_code"] is None


def test_expired_worker_does_not_mark_a_failure(db: sessionmaker[Session]) -> None:
    material_id, _prop_id, job_id = _world(db)
    _attempts(db, job_id, 1)
    moment = datetime.now(timezone.utc)
    model = _ExpireModel([ModelCallError(FAILURE_SERVER)], db, job_id, moment)
    status = _run(db, model, moment)
    assert status is not None and status.outcome == "rejected"
    assert _material(db, material_id)["parse_status"] == "parsed"
    assert _job(db, job_id)["status"] == "running"


def test_deleted_during_the_call_is_not_marked_extraction_failed(db: sessionmaker[Session]) -> None:
    material_id, _prop_id, job_id = _world(db)
    _attempts(db, job_id, 1)
    model = _DeleteModel(db, material_id)
    status = _run(db, model)
    assert status is not None and status.outcome == "failed"
    assert model.calls == 1
    assert _job(db, job_id)["status"] == "failed"
    assert _material(db, material_id)["parse_status"] == "parsed"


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


class _DeleteModel:
    def __init__(self, factory: sessionmaker[Session], material_id: uuid.UUID) -> None:
        self.factory = factory
        self.material_id = material_id
        self.calls = 0

    def complete(
        self,
        context: AgentContext,
        *,
        repair_error: str | None,
        timeout_seconds: float,
    ) -> Mapping[str, object]:
        del context, repair_error, timeout_seconds
        self.calls += 1
        session = self.factory()
        try:
            session.execute(
                text(
                    """
                    UPDATE materials
                    SET deleted_at = now(),
                        content_text = NULL,
                        parsed_text = NULL,
                        storage_key = NULL
                    WHERE id = :id
                    """
                ),
                {"id": self.material_id},
            )
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
        raise ModelCallError(FAILURE_SERVER)


def _run(
    factory: sessionmaker[Session],
    model: object,
    moment: datetime | None = None,
    *,
    max_calls: int = 3,
):
    _bind(factory, model, max_calls=max_calls)
    now = moment or datetime.now(timezone.utc)
    scope = active_scope_or_none(factory, ("extract_material",))
    return run_extract_iteration(
        factory,
        "worker-extract",
        now,
        clock=lambda: now,
        authorized_user_id=scope[0] if scope else None,
        authorization_generation=scope[1] if scope else None,
    )


def _bind(
    factory: sessionmaker[Session],
    model: object,
    *,
    max_calls: int = 3,
) -> None:
    register_extract_material_handler(factory, _gateway(model, factory, max_calls))


def _gateway(
    model: object,
    factory: sessionmaker[Session] | None = None,
    max_calls: int = 3,
) -> AgentGateway:
    settings = Settings(
        _env_file=None,
        database_url=os.environ["DATABASE_URL"],
        llm_enabled=True,
        llm_api_key="test-key",
        llm_model="fake",
        llm_max_calls_per_job=max_calls,
    )
    budget_factory = None
    if factory is not None:
        budget_factory = lambda job: PostgresJobCallBudget(factory, job, max_calls)
    return AgentGateway(settings, model, budget_factory=budget_factory)  # type: ignore[arg-type]


def _model(steps: list[object]) -> _RecordingModel:
    return _RecordingModel(steps)


def _candidate(excerpt: str = "月租金4500元", code: str = "rent_monthly") -> dict[str, object]:
    return {
        "target_item_code": code,
        "name": "月租金",
        "category": "cost",
        "nature": "fact",
        "value": {"text": "4500元/月", "number": 4500, "unit": "元/月"},
        "excerpt": excerpt,
        "locator": {"page": 1, "char_start": 0, "char_end": 8},
        "relation_to_existing": "new",
        "confidence": 0.8,
        "uncertainty_note": "",
    }


def _world(
    factory: sessionmaker[Session],
    *,
    payload: dict[str, object] | None = None,
    parse_status: str = "parsed",
    parsed_text: str | None = _TEXT,
    link: bool = True,
    deleted: bool = False,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    with _tx(factory) as session:
        user = User(
            email=f"{_PREFIX}{uuid.uuid4().hex}@example.com",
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
        material = Material(
            plan_id=plan.id,
            title="note.txt",
            material_type="text",
            origin="upload",
            content_text=None if deleted else "月租金4500元",
            parsed_text=None if deleted else parsed_text,
            mime_type="text/plain",
            byte_size=12,
            parse_status=parse_status,
            uploaded_by=user.id,
            deleted_at=datetime.now(timezone.utc) if deleted else None,
        )
        session.add(material)
        session.flush()
        if link and not deleted:
            session.add(
                MaterialLink(
                    material_id=material.id,
                    target_type="property",
                    target_id=prop.id,
                    linked_by=user.id,
                )
            )
        body = {"material_id": str(material.id)}
        if payload is not None:
            body = payload
        job = enqueue(
            session,
            task_type="extract_material",
            target_type="material",
            target_id=material.id,
            user_id=user.id,
            enqueue_key=uuid.uuid4().hex,
            payload=body,
        )
        authorize_job(session, job.id, user.id)
        return material.id, prop.id, job.id


def _seed_item(factory: sessionmaker[Session], property_id: uuid.UUID) -> None:
    with _tx(factory) as session:
        session.add(
            InformationItem(
                property_id=property_id,
                item_code="payment_terms",
                name="押一付三",
                category="cost",
                nature="fact",
                value_text="押一付三",
                confirm_status="pending",
                version=1,
            )
        )


def _invalid(factory: sessionmaker[Session], setup: str, payload: str | None) -> tuple[uuid.UUID, uuid.UUID]:
    if setup == "missing":
        with _tx(factory) as session:
            user = User(
                email=f"{_PREFIX}{uuid.uuid4().hex}@example.com",
                password_hash="not-used",
                display_name="Stella",
            )
            session.add(user)
            session.flush()
            missing = uuid.uuid4()
            job = enqueue(
                session,
                task_type="extract_material",
                target_type="material",
                target_id=missing,
                user_id=user.id,
                enqueue_key=uuid.uuid4().hex,
                payload={"material_id": str(missing)},
            )
            authorize_job(session, job.id, user.id)
            return missing, job.id
    deleted = setup == "deleted"
    status = "pending" if setup == "pending" else "parsed"
    if setup in {"empty", "deleted"}:
        text_value = None
    elif setup == "blank":
        text_value = " \r\n\t "
    else:
        text_value = _TEXT
    linked = setup not in {"unlinked", "deleted"}
    material_id, _prop_id, job_id = _world(
        factory,
        parse_status=status,
        parsed_text=text_value,
        link=linked,
        deleted=deleted,
        payload={"material_id": "not-the-target"} if payload == "mismatch" else None,
    )
    if setup == "mismatch":
        return material_id, job_id
    if setup == "multi":
        with _tx(factory) as session:
            plan_id = session.execute(
                text("SELECT plan_id FROM materials WHERE id = :id"),
                {"id": material_id},
            ).scalar_one()
            other = Property(plan_id=plan_id, name="other")
            session.add(other)
            session.flush()
            owner = session.execute(
                text("SELECT uploaded_by FROM materials WHERE id = :id"),
                {"id": material_id},
            ).scalar_one()
            session.add(
                MaterialLink(
                    material_id=material_id,
                    target_type="property",
                    target_id=other.id,
                    linked_by=owner,
                )
            )
    return material_id, job_id


def _enqueue(factory: sessionmaker[Session], material_id: uuid.UUID, key: str) -> uuid.UUID:
    with _tx(factory) as session:
        owner = session.execute(
            text("SELECT uploaded_by FROM materials WHERE id = :id"),
            {"id": material_id},
        ).scalar_one()
        job = enqueue(
            session,
            task_type="extract_material",
            target_type="material",
            target_id=material_id,
            user_id=owner,
            enqueue_key=key,
            payload={"material_id": str(material_id)},
        )
        authorize_job(session, job.id, owner)
    return job.id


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


def _job_audit(factory: sessionmaker[Session], job_id: uuid.UUID) -> tuple:
    session = factory()
    try:
        row = session.execute(
            text(
                "SELECT model, prompt_version, tokens_in, tokens_out, latency_ms "
                "FROM agent_jobs WHERE id = :id"
            ),
            {"id": job_id},
        ).one()
    finally:
        session.close()
    return tuple(row)


def _job(factory: sessionmaker[Session], job_id: uuid.UUID) -> dict:
    session = factory()
    try:
        row = session.execute(
            text(
                """
                SELECT status, error_code, last_error, attempt, next_attempt_at
                FROM agent_jobs WHERE id = :id
                """
            ),
            {"id": job_id},
        ).mappings().one()
    finally:
        session.close()
    return dict(row)


def _job_payload(factory: sessionmaker[Session], job_id: uuid.UUID) -> dict:
    session = factory()
    try:
        payload = session.execute(
            text("SELECT payload FROM agent_jobs WHERE id = :id"),
            {"id": job_id},
        ).scalar_one()
    finally:
        session.close()
    return dict(payload)


def _material(factory: sessionmaker[Session], material_id: uuid.UUID) -> dict:
    session = factory()
    try:
        row = session.execute(
            text("SELECT parse_status, parsed_text FROM materials WHERE id = :id"),
            {"id": material_id},
        ).mappings().one()
    finally:
        session.close()
    return dict(row)


def _assertions(factory: sessionmaker[Session], material_id: uuid.UUID) -> list[dict]:
    session = factory()
    try:
        rows = session.execute(
            text(
                """
                SELECT item.confirm_status, item.property_id, item.item_code,
                       item.name, item.category, item.nature, item.unit,
                       item.condition_label, item.value_text, item.value_num,
                       assertion.source_type, assertion.origin_claim_id,
                       assertion.agent_job_id, assertion.excerpt,
                       assertion.locator
                FROM source_assertions AS assertion
                JOIN information_items AS item ON item.id = assertion.item_id
                WHERE assertion.material_id = :material_id
                ORDER BY assertion.created_at
                """
            ),
            {"material_id": material_id},
        ).mappings()
        return [dict(row) for row in rows]
    finally:
        session.close()


def _purge(factory: sessionmaker[Session]) -> None:
    session = factory()
    try:
        allow_history_maintenance(session)
        session.execute(
            text(
                """
                DELETE FROM information_history
                WHERE item_id IN (
                    SELECT id FROM information_items
                    WHERE property_id IN (
                        SELECT id FROM properties
                        WHERE plan_id IN (
                            SELECT id FROM rental_plans
                            WHERE user_id IN (SELECT id FROM users WHERE email LIKE 'm11e-%@example.com')
                        )
                    )
                )
                """
            )
        )
        session.execute(
            text(
                """
                DELETE FROM source_assertions
                WHERE material_id IN (
                    SELECT id FROM materials
                    WHERE uploaded_by IN (SELECT id FROM users WHERE email LIKE 'm11e-%@example.com')
                )
                OR item_id IN (
                    SELECT id FROM information_items
                    WHERE property_id IN (
                        SELECT id FROM properties
                        WHERE plan_id IN (
                            SELECT id FROM rental_plans
                            WHERE user_id IN (SELECT id FROM users WHERE email LIKE 'm11e-%@example.com')
                        )
                    )
                )
                """
            )
        )
        session.execute(
            text(
                """
                DELETE FROM information_items
                WHERE property_id IN (
                    SELECT id FROM properties
                    WHERE plan_id IN (
                        SELECT id FROM rental_plans
                        WHERE user_id IN (SELECT id FROM users WHERE email LIKE 'm11e-%@example.com')
                    )
                )
                """
            )
        )
        session.execute(
            text("DELETE FROM agent_jobs WHERE user_id IN (SELECT id FROM users WHERE email LIKE 'm11e-%@example.com')")
        )
        session.execute(
            text(
                """
                DELETE FROM material_links
                WHERE material_id IN (
                    SELECT id FROM materials
                    WHERE uploaded_by IN (SELECT id FROM users WHERE email LIKE 'm11e-%@example.com')
                )
                """
            )
        )
        session.execute(
            text(
                """
                DELETE FROM materials
                WHERE uploaded_by IN (SELECT id FROM users WHERE email LIKE 'm11e-%@example.com')
                """
            )
        )
        session.execute(
            text(
                """
                DELETE FROM properties
                WHERE plan_id IN (
                    SELECT id FROM rental_plans
                    WHERE user_id IN (SELECT id FROM users WHERE email LIKE 'm11e-%@example.com')
                )
                """
            )
        )
        session.execute(
            text(
                """
                DELETE FROM rental_plans
                WHERE user_id IN (SELECT id FROM users WHERE email LIKE 'm11e-%@example.com')
                """
            )
        )
        session.execute(text("DELETE FROM users WHERE email LIKE 'm11e-%@example.com'"))
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
