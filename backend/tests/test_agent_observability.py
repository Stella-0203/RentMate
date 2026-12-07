"""C3.2 observability: counts, evidence drop reasons, and safe audit logs."""

import json
import logging
import uuid
from types import SimpleNamespace

from app.core.settings import Settings
from app.modules.agent.evidence import EvidenceResult, filter_evidence
from app.modules.agent.execution import HandlerResult, _log_audit
from app.modules.agent.gateway import AgentGateway, FakeMaterialModel
from app.modules.agent.llm import (
    FAILURE_SCHEMA,
    FAILURE_SERVER,
    AgentContext,
    ModelCallError,
    ModelOutput,
)
from app.modules.agent.schemas import MaterialCandidates

_SOURCE = "现场记录：月租金4500元，面积：78平方米。"


def _candidate(excerpt: str, code: str = "rent_monthly") -> dict[str, object]:
    return {
        "target_item_code": code,
        "name": "月租金" if code == "rent_monthly" else "面积",
        "category": "cost",
        "nature": "fact",
        "value": {"text": "4500元/月", "number": 4500, "unit": "元/月"},
        "excerpt": excerpt,
        "locator": {"page": 1, "char_start": 0, "char_end": 8},
        "relation_to_existing": "new",
        "confidence": 0.8,
        "uncertainty_note": "",
    }


def _materials(*excerpts: str) -> MaterialCandidates:
    return MaterialCandidates.model_validate(
        {"candidates": [_candidate(excerpt) for excerpt in excerpts]}
    )


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        database_url="postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate",
        llm_enabled=True,
        llm_api_key="test-key",
        llm_model="fake-model",
        llm_max_calls_per_job=3,
    )


def _gateway(steps: list[object]) -> tuple[AgentGateway, FakeMaterialModel]:
    model = FakeMaterialModel(steps)  # type: ignore[arg-type]
    return AgentGateway(_settings(), model), model


def _context() -> AgentContext:
    return AgentContext(task_type="extract_material", text=_SOURCE)


def test_evidence_all_candidates_pass() -> None:
    result = filter_evidence(_materials("月租金4500元", "面积：78平方米"), _SOURCE)
    assert result.dropped == 0
    assert result.drop_reasons == {}
    assert isinstance(result.output, MaterialCandidates)
    assert len(result.output.candidates) == 2


def test_evidence_partial_drop_has_reason_counts() -> None:
    result = filter_evidence(
        _materials("月租金4500元", "面积 78平方米"),
        _SOURCE,
    )
    assert result.dropped == 1
    assert result.drop_reasons == {"excerpt_not_located": 1}
    assert isinstance(result.output, MaterialCandidates)
    assert [item.excerpt for item in result.output.candidates] == ["月租金4500元"]


def test_gateway_records_multi_candidate_counts_and_finish_reason() -> None:
    gateway, _model = _gateway(
        [
            ModelOutput(
                {"candidates": [_candidate("月租金4500元"), _candidate("面积：78平方米")]},
                model="fake-model",
                tokens_in=11,
                tokens_out=22,
                finish_reason="stop",
            )
        ]
    )
    result = gateway.execute(_context())
    assert result.ok is True
    assert result.raw_candidate_count == 2
    assert result.schema_candidate_count == 2
    assert result.finish_reason == "stop"
    assert (result.tokens_in, result.tokens_out) == (11, 22)


def test_gateway_records_single_candidate_count() -> None:
    gateway, _model = _gateway(
        [ModelOutput({"candidates": [_candidate("月租金4500元")]}, model="m", tokens_in=1, tokens_out=2)]
    )
    result = gateway.execute(_context())
    assert result.ok is True
    assert (result.raw_candidate_count, result.schema_candidate_count) == (1, 1)


def test_gateway_schema_failure_keeps_raw_candidate_count() -> None:
    broken = {"candidates": [{"name": "月租金"}]}
    gateway, model = _gateway([broken, broken])
    result = gateway.execute(_context())
    assert result.ok is False
    assert result.failure == FAILURE_SCHEMA
    assert result.raw_candidate_count == 1
    assert result.schema_candidate_count is None
    assert len(model.calls) == 2


def test_gateway_length_reports_truncation_without_counts() -> None:
    gateway, _model = _gateway(
        [
            ModelCallError(
                FAILURE_SCHEMA,
                tokens_in=10,
                tokens_out=20,
                latency_ms=30,
                truncated=True,
                empty_content=True,
                finish_reason="length",
            )
        ]
    )
    result = gateway.execute(_context())
    assert result.ok is False
    assert result.truncated is True
    assert result.finish_reason == "length"
    assert result.raw_candidate_count is None
    assert result.schema_candidate_count is None


def test_gateway_request_failure_has_no_counts() -> None:
    gateway, _model = _gateway([ModelCallError(FAILURE_SERVER)])
    result = gateway.execute(_context())
    assert result.ok is False
    assert result.failure == FAILURE_SERVER
    assert result.raw_candidate_count is None
    assert result.schema_candidate_count is None
    assert result.finish_reason is None


def test_audit_log_has_counts_and_never_leaks_content(caplog) -> None:
    job = SimpleNamespace(id=uuid.uuid4(), task_type="extract_material")
    output = _materials("SECRET_EXCERPT_SHOULD_NOT_APPEAR")
    checked = EvidenceResult(
        output=_materials("月租金4500元"),
        dropped=1,
        drop_reasons={"excerpt_not_located": 1},
    )
    result = HandlerResult(
        action="success",
        output=output,
        model="fake-model",
        prompt_version="agent4.5",
        tokens_in=11,
        tokens_out=22,
        latency_ms=33,
        finish_reason="stop",
        raw_candidate_count=2,
        schema_candidate_count=2,
    )
    with caplog.at_level(logging.INFO, logger="rentmate.agent.execution"):
        _log_audit(job, result, "succeeded", "completed", checked=checked, persisted_count=1)

    record = next(
        item for item in caplog.records if item.getMessage().startswith("agent_audit ")
    )
    text = record.getMessage()
    payload = json.loads(text[len("agent_audit ") :])
    assert payload["job_id"] == str(job.id)
    assert payload["task_type"] == "extract_material"
    assert payload["outcome"] == "succeeded"
    assert payload["stage"] == "completed"
    assert payload["finish_reason"] == "stop"
    assert payload["tokens_in"] == 11
    assert payload["tokens_out"] == 22
    assert payload["raw_candidate_count"] == 2
    assert payload["schema_candidate_count"] == 2
    assert payload["evidence_input_count"] == 2
    assert payload["evidence_kept_count"] == 1
    assert payload["evidence_dropped"] == 1
    assert payload["evidence_drop_reasons"] == {"excerpt_not_located": 1}
    assert payload["persisted_count"] == 1
    assert "SECRET_EXCERPT_SHOULD_NOT_APPEAR" not in text
    assert "test-key" not in text
    assert _SOURCE not in text


def test_audit_log_distinguishes_empty_content(caplog) -> None:
    job = SimpleNamespace(id=uuid.uuid4(), task_type="extract_material")
    result = HandlerResult(
        action="failure",
        error_code=FAILURE_SCHEMA,
        last_error="empty_content",
        finish_reason="stop",
        empty_content=True,
    )
    with caplog.at_level(logging.INFO, logger="rentmate.agent.execution"):
        _log_audit(job, result, "failed", "schema")

    text = next(
        item.getMessage() for item in caplog.records if item.getMessage().startswith("agent_audit ")
    )
    payload = json.loads(text[len("agent_audit ") :])
    assert payload["empty_content"] is True
    assert payload["stage"] == "schema"
    assert payload["schema_candidate_count"] is None
    assert payload["error_code"] == FAILURE_SCHEMA


def test_audit_log_marks_persistence_failure(caplog) -> None:
    job = SimpleNamespace(id=uuid.uuid4(), task_type="extract_material")
    result = HandlerResult(
        action="success",
        output=_materials("月租金4500元"),
        raw_candidate_count=1,
        schema_candidate_count=1,
    )
    with caplog.at_level(logging.INFO, logger="rentmate.agent.execution"):
        _log_audit(job, result, "failed", "persist", persisted_count=None)

    text = next(
        item.getMessage() for item in caplog.records if item.getMessage().startswith("agent_audit ")
    )
    payload = json.loads(text[len("agent_audit ") :])
    assert payload["stage"] == "persist"
    assert payload["error_code"] == "persistence_error"
    assert payload["persisted_count"] is None
