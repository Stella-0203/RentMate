"""Gateway behavior for extract_material. No worker, no agent_jobs, no live model."""

from app.core.settings import Settings
from app.modules.agent.gateway import AgentGateway, FakeMaterialModel
from app.modules.agent.llm import (
    CALL_TIMEOUT_SECONDS,
    FAILURE_CONFIG,
    FAILURE_FORBIDDEN,
    FAILURE_RATE_LIMITED,
    FAILURE_SCHEMA,
    FAILURE_SERVER,
    FAILURE_TIMEOUT,
    FAILURE_UNAUTHORIZED,
    FAILURE_UNSUPPORTED,
    AgentContext,
    ModelCallError,
)

_DATABASE_URL = "postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate"


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": _DATABASE_URL,
        "llm_enabled": True,
        "llm_api_key": "test-key",
        "llm_model": "fake-model",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _candidate() -> dict[str, object]:
    return {
        "target_item_code": "rent_monthly",
        "name": "月租金",
        "category": "cost",
        "nature": "fact",
        "value": {"text": "4500元/月", "number": 4500, "unit": "元/月"},
        "excerpt": "月租金4500元",
        "locator": {"page": 1, "char_start": 0, "char_end": 8},
        "relation_to_existing": "new",
        "confidence": 0.8,
        "uncertainty_note": "",
    }


def _context() -> AgentContext:
    return AgentContext(task_type="extract_material", text="材料里写月租金4500元")


def _gateway(steps: list[object], **overrides: object) -> tuple[AgentGateway, FakeMaterialModel]:
    model = FakeMaterialModel(steps)  # type: ignore[arg-type]
    return AgentGateway(_settings(**overrides), model), model


def test_valid_fake_result_passes_schema() -> None:
    gateway, model = _gateway([{"candidates": [_candidate()]}])
    result = gateway.execute(_context())
    assert result.ok is True
    assert result.failure is None
    assert result.retryable is False
    assert len(result.candidates) == 1
    assert result.candidates[0].target_item_code == "rent_monthly"
    assert result.candidates[0].relation_to_existing == "new"
    assert result.candidates[0].condition_label is None
    assert model.calls == [(None, CALL_TIMEOUT_SECONDS)]
    assert CALL_TIMEOUT_SECONDS == 120


def test_schema_error_is_repaired_once() -> None:
    broken = {"candidates": [{"name": "月租金"}]}
    gateway, model = _gateway([broken, {"candidates": [_candidate()]}])
    result = gateway.execute(_context())
    assert result.ok is True
    assert len(model.calls) == 2
    assert model.calls[0][0] is None
    assert model.calls[1][0]
    assert _context().text not in (model.calls[1][0] or "")


def test_schema_error_after_one_repair_is_a_failed_result() -> None:
    broken = {"candidates": [{"name": "月租金"}]}
    gateway, model = _gateway([broken, broken])
    result = gateway.execute(_context())
    assert result.ok is False
    assert result.failure == FAILURE_SCHEMA
    assert result.retryable is True
    assert result.candidates == ()
    assert len(model.calls) == 2


def test_transport_errors_keep_a_stable_retry_class() -> None:
    cases = [
        (FAILURE_TIMEOUT, True),
        (FAILURE_RATE_LIMITED, True),
        (FAILURE_SERVER, True),
        (FAILURE_UNAUTHORIZED, False),
        (FAILURE_FORBIDDEN, False),
    ]
    for code, retryable in cases:
        gateway, model = _gateway([ModelCallError(code)])
        result = gateway.execute(_context())
        assert result.ok is False
        assert result.failure == code
        assert result.retryable is retryable
        assert len(model.calls) == 1


def test_missing_config_is_not_retryable_and_does_not_call_the_model() -> None:
    cases = [
        {"llm_enabled": False, "llm_api_key": "test-key", "llm_model": "fake-model"},
        {"llm_enabled": True, "llm_api_key": "", "llm_model": "fake-model"},
        {"llm_enabled": True, "llm_api_key": "   ", "llm_model": "fake-model"},
        {"llm_enabled": True, "llm_api_key": "test-key", "llm_model": ""},
    ]
    for overrides in cases:
        gateway, model = _gateway([{"candidates": [_candidate()]}], **overrides)
        result = gateway.execute(_context())
        assert result.ok is False
        assert result.failure == FAILURE_CONFIG
        assert result.retryable is False
        assert model.calls == []
        assert "test-key" not in str(result)


def test_other_task_types_are_not_called() -> None:
    gateway, model = _gateway([{"candidates": [_candidate()]}])
    result = gateway.execute(AgentContext(task_type="extract_commitments", text="不调用"))
    assert result.ok is False
    assert result.failure == FAILURE_UNSUPPORTED
    assert result.retryable is False
    assert model.calls == []
