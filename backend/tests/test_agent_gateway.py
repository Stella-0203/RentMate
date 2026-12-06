"""Gateway behavior for extract_material. No worker, no agent_jobs, no live model."""

from app.core.settings import Settings
from app.modules.agent.gateway import AgentGateway, FakeMaterialModel
from app.modules.agent.jobs import LEASE
from app.modules.agent.prompting import PROMPT_VERSION
from app.modules.agent.schemas import Claims, ContractItems, MaterialCandidates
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
    ModelOutput,
)

_DATABASE_URL = "postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate"


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": _DATABASE_URL,
        "llm_enabled": True,
        "llm_api_key": "test-key",
        "llm_model": "fake-model",
        "llm_max_calls_per_job": 3,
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


def test_persistence_invalid_value_triggers_one_repair() -> None:
    broken_candidate = _candidate()
    broken_candidate["value"] = {}
    gateway, model = _gateway(
        [{"candidates": [broken_candidate]}, {"candidates": [_candidate()]}]
    )

    result = gateway.execute(_context())

    assert result.ok is True
    assert len(model.calls) == 2
    assert model.calls[0][0] is None
    assert model.calls[1][0] is not None


def test_wrong_top_level_key_gets_one_repair() -> None:
    gateway, model = _gateway(
        [{"items": [_candidate()]}, {"candidates": [_candidate()]}]
    )

    result = gateway.execute(_context())

    assert result.ok is True
    assert len(model.calls) == 2


def test_truncated_output_is_non_retryable_and_skips_repair() -> None:
    gateway, model = _gateway(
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

    result = gateway.execute(_context())

    assert result.ok is False
    assert result.failure == FAILURE_SCHEMA
    assert result.retryable is False
    assert result.truncated is True
    assert result.empty_content is True
    assert result.finish_reason == "length"
    assert (result.tokens_in, result.tokens_out) == (1245, 2048)
    assert result.latency_ms == 7000
    assert len(model.calls) == 1


def test_empty_content_is_retryable_and_repair_usage_is_aggregated() -> None:
    first = ModelCallError(
        FAILURE_SCHEMA,
        tokens_in=10,
        tokens_out=20,
        latency_ms=30,
        empty_content=True,
        finish_reason="stop",
    )
    second = ModelOutput(
        {"candidates": [_candidate()]},
        model="fake-model",
        tokens_in=5,
        tokens_out=6,
    )
    gateway, model = _gateway([first, second])

    result = gateway.execute(_context())

    assert result.ok is True
    assert len(model.calls) == 2
    assert (result.tokens_in, result.tokens_out) == (15, 26)
    assert result.latency_ms is not None and result.latency_ms >= 30


def test_parse_failure_usage_is_kept_when_repair_succeeds() -> None:
    first = ModelCallError(
        FAILURE_SCHEMA,
        tokens_in=7,
        tokens_out=9,
        latency_ms=11,
        finish_reason="stop",
    )
    second = ModelOutput(
        {"candidates": [_candidate()]},
        model="fake-model",
        tokens_in=5,
        tokens_out=6,
    )
    gateway, model = _gateway([first, second])

    result = gateway.execute(_context())

    assert result.ok is True
    assert len(model.calls) == 2
    assert (result.tokens_in, result.tokens_out) == (12, 15)
    assert result.latency_ms is not None and result.latency_ms >= 11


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


def _claim_body(excerpt: str = "中介说可以谈到 4200") -> dict[str, object]:
    return {
        "claim_type": "commitment",
        "content": "可谈到 4200",
        "excerpt": excerpt,
        "locator": {"char_start": 0, "char_end": 12},
        "relation_to_existing": "可能低于现有租金",
        "confidence": 0.4,
        "uncertainty_note": "",
    }


def _contract_body() -> dict[str, object]:
    items: list[dict[str, object]] = []
    for index in range(10):
        if index == 0:
            items.append(
                {
                    "item_code": "rent",
                    "found": True,
                    "excerpt": "月租金4500元",
                    "locator": None,
                    "value_hint": "4500",
                }
            )
        else:
            items.append({"item_code": f"item-{index}", "found": False})
    return {"items": items}


def test_three_output_schemas_are_dispatched() -> None:
    cases = [
        ("extract_material", {"candidates": [_candidate()]}, MaterialCandidates),
        ("organize_observation", {"claims": [_claim_body()]}, Claims),
        ("extract_commitments", {"claims": [_claim_body()]}, Claims),
        ("extract_contract_items", _contract_body(), ContractItems),
    ]
    for task_type, payload, expected in cases:
        gateway, model = _gateway([payload])
        result = gateway.execute(AgentContext(task_type=task_type, text="原文"))
        assert result.ok is True
        assert result.failure is None
        assert isinstance(result.output, expected)
        assert len(model.calls) == 1
    material, _model = _gateway([{"candidates": []}])
    empty = material.execute(_context())
    assert empty.ok is True
    assert empty.candidates == ()
    assert isinstance(empty.output, MaterialCandidates)
    assert empty.output.candidates == []


def test_claim_schema_repairs_once_and_then_fails() -> None:
    broken = {"claims": [{"content": "只有内容"}]}
    gateway, model = _gateway([broken, {"claims": [_claim_body()]}])
    result = gateway.execute(AgentContext(task_type="organize_observation", text="原文"))
    assert result.ok is True
    assert isinstance(result.output, Claims)
    assert len(model.calls) == 2
    failed_gateway, failed_model = _gateway([broken, broken])
    failed = failed_gateway.execute(AgentContext(task_type="extract_commitments", text="原文"))
    assert failed.ok is False
    assert failed.failure == FAILURE_SCHEMA
    assert failed.retryable is True
    assert failed.output is None
    assert len(failed_model.calls) == 2


def test_contract_schema_repairs_once() -> None:
    gateway, model = _gateway([{"items": []}, _contract_body()])
    result = gateway.execute(AgentContext(task_type="extract_contract_items", text="合同"))
    assert result.ok is True
    assert isinstance(result.output, ContractItems)
    assert len(result.output.items) == 10
    assert len(model.calls) == 2


def test_gateway_does_not_drop_an_excerpt_missing_from_the_text() -> None:
    gateway, _model = _gateway([{"candidates": [_candidate()]}])
    result = gateway.execute(AgentContext(task_type="extract_material", text="这里没有那句摘录"))
    assert result.ok is True
    assert result.candidates[0].excerpt == "月租金4500元"


def test_other_task_types_are_not_called() -> None:
    gateway, model = _gateway([{"candidates": [_candidate()]}])
    result = gateway.execute(AgentContext(task_type="summarize_comparison", text="不调用"))
    assert result.ok is False
    assert result.failure == FAILURE_UNSUPPORTED
    assert result.retryable is False
    assert model.calls == []


def test_renew_is_called_before_and_after_each_model_call() -> None:
    calls: list[str] = []

    def renew() -> bool:
        calls.append("renew")
        return True

    gateway, model = _gateway([{"candidates": [_candidate()]}])
    result = gateway.execute(_context(), renew=renew)
    assert result.ok is True
    assert len(model.calls) == 1
    assert len(calls) == 2  # before and after the single model call


def test_renewal_failure_prevents_the_model_call() -> None:
    gateway, model = _gateway([{"candidates": [_candidate()]}])
    result = gateway.execute(_context(), renew=lambda: False)
    assert result.ok is False
    assert result.failure == FAILURE_SERVER
    assert result.retryable is True
    assert model.calls == []
    assert result.latency_ms is None


def test_provider_metadata_is_propagated_from_model_output() -> None:
    payload = {"candidates": [_candidate()]}

    class _MetadataModel(FakeMaterialModel):
        def complete(self, context, *, repair_error, timeout_seconds):
            self.calls.append((repair_error, timeout_seconds))
            return ModelOutput(
                payload,
                model="provider-model",
                tokens_in=11,
                tokens_out=22,
            )

    gateway = AgentGateway(_settings(), _MetadataModel([]))
    result = gateway.execute(_context())
    assert result.ok is True
    assert result.model == "provider-model"
    assert result.prompt_version == PROMPT_VERSION
    assert result.tokens_in == 11
    assert result.tokens_out == 22
    assert result.latency_ms is not None and result.latency_ms >= 0


def test_fake_without_usage_leaves_tokens_null_but_records_model_and_latency() -> None:
    gateway, _model = _gateway([{"candidates": [_candidate()]}])
    result = gateway.execute(_context())
    assert result.ok is True
    assert result.model == "fake-model"
    assert result.prompt_version == PROMPT_VERSION
    assert result.tokens_in is None
    assert result.tokens_out is None
    assert result.latency_ms is not None and result.latency_ms >= 0


def test_two_model_calls_fit_inside_the_five_minute_lease() -> None:
    assert CALL_TIMEOUT_SECONDS * 2 < LEASE.total_seconds()
