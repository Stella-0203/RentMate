"""P3.2-B-R2: prompt contracts, Claims compatibility, layered failure diagnostics.

No network and no database are used in this module.
"""

import json
import logging
import re
import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.settings import Settings
from app.modules.agent.budget import ModelCallBudgetExceeded
from app.modules.agent.commitments import (
    CommunicationLocator,
    CommunicationValueSummary,
    CommunicationVersionContext,
    FakeCommunicationSource,
    make_extract_commitments_handler,
)
from app.modules.agent.evidence import filter_evidence
from app.modules.agent.execution import HandlerResult, _log_audit, failure_detail
from app.modules.agent.gateway import AgentGateway, FakeMaterialModel
from app.modules.agent.llm import (
    FAILURE_BUDGET,
    FAILURE_SCHEMA,
    SCHEMA_EMPTY_CONTENT,
    SCHEMA_INVALID_JSON,
    SCHEMA_OUTPUT_TRUNCATED,
    AgentContext,
    ModelCallError,
)
from app.modules.agent.prompting import PROMPT_VERSION, load_prompt
from app.modules.agent.schemas import CandidateLocator, Claims, ContractItems

_DATABASE_URL = "postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate"
_FENCE = re.compile(r"```json\n(.*?)\n```", re.S)
_SOURCE = "看房记录：卧室窗户关紧后还能感觉到漏风，需要进一步确认。"
_EXCERPT = "卧室窗户关紧后还能感觉到漏风"
_CONTRACT_CODES = [
    "rent",
    "deposit",
    "payment_cycle",
    "other_fees",
    "lease_term",
    "handover",
    "repair",
    "usage_limit",
    "early_exit",
    "deposit_refund",
]


def _settings(max_calls: int = 1) -> Settings:
    return Settings(
        _env_file=None,
        database_url=_DATABASE_URL,
        llm_enabled=True,
        llm_api_key="test-key",
        llm_model="fake-model",
        llm_max_calls_per_job=max_calls,
    )


def _gateway(steps: list[Any], max_calls: int = 1, **kwargs: Any) -> tuple[AgentGateway, FakeMaterialModel]:
    model = FakeMaterialModel(steps)
    return AgentGateway(_settings(max_calls), model, **kwargs), model


def _claim(**overrides: Any) -> dict[str, Any]:
    claim: dict[str, Any] = {
        "claim_type": "condition",
        "content": "卧室窗户关闭后仍有轻微漏风",
        "excerpt": _EXCERPT,
        "locator": {"page": None, "char_start": None, "char_end": None},
        "relation_to_existing": "已有档案未记录，建议作为新增待确认信息",
        "confidence": 0.82,
        "uncertainty_note": "",
    }
    claim.update(overrides)
    return claim


def _claims_context(text: str = _SOURCE) -> AgentContext:
    return AgentContext(task_type="extract_commitments", text=text)


# --- R1: prompt contracts -------------------------------------------------


def test_prompt_version_is_bumped_for_the_output_contract_release() -> None:
    assert PROMPT_VERSION == "agent4.6"


@pytest.mark.parametrize("task", ["extract_commitments", "organize_observation"])
def test_claim_prompts_contain_schema_valid_json_examples(task: str) -> None:
    blocks = _FENCE.findall(load_prompt(task))
    assert len(blocks) == 2
    one = Claims.model_validate(json.loads(blocks[0]))
    empty = Claims.model_validate(json.loads(blocks[1]))
    assert len(one.claims) == 1
    assert one.claims[0].locator == CandidateLocator(page=None, char_start=None, char_end=None)
    if task == "extract_commitments":
        assert one.claims[0].uncertainty_note == ""
    else:
        assert isinstance(one.claims[0].uncertainty_note, str)
    assert empty.claims == []
    assert json.loads(blocks[1]) == {"claims": []}


@pytest.mark.parametrize("task", ["extract_commitments", "organize_observation"])
def test_claim_prompts_state_shape_types_locator_and_prohibitions(task: str) -> None:
    text = load_prompt(task)
    for required in (
        '{"claims": [ ... ]}',
        '{"claims":[]}',
        '{"page": null, "char_start": null, "char_end": null}',
        "不得省略",
        "不得用 `null`、空字符串",
        "目标由用户后续确认",
        "target_item_code",
        "target_item_name",
        "condition_label",
        "relation_to_existing",
        "confidence",
        "uncertainty_note",
        "source_observation_id",
        "额外字段",
        "不得猜测定位",
    ):
        assert required in text, (task, required)
    assert "裸数组" in text
    assert "items" in text and "candidates" in text


def test_contract_prompt_has_ten_item_schema_valid_example() -> None:
    text = load_prompt("extract_contract_items")
    blocks = _FENCE.findall(text)
    assert len(blocks) == 1
    parsed = ContractItems.model_validate(json.loads(blocks[0]))
    assert [item.item_code for item in parsed.items] == _CONTRACT_CODES
    assert any(item.found for item in parsed.items)
    assert any(not item.found for item in parsed.items)
    for required in (
        '{"items": [ ... ]}',
        "恰好十项",
        "布尔值",
        "不得新增 `id`、`status` 等额外字段",
        "不得用字符串或空字符串代替对象",
    ):
        assert required in text


def test_material_prompt_forbids_server_side_fields() -> None:
    text = load_prompt("extract_material")
    assert "source_observation_id" in text
    assert "不得新增 `id`、`status` 等额外字段" in text


# --- R2: lossless structural compatibility for Claims ---------------------


@pytest.mark.parametrize("variant", ["missing", "null", "empty_string", "empty_object"])
def test_claim_locator_structural_empties_become_unknown_locator(variant: str) -> None:
    claim = _claim()
    if variant == "missing":
        claim.pop("locator")
    elif variant == "null":
        claim["locator"] = None
    elif variant == "empty_string":
        claim["locator"] = ""
    else:
        claim["locator"] = {}
    gateway, model = _gateway([{"claims": [claim]}], max_calls=1)

    result = gateway.execute(_claims_context())

    assert result.ok is True
    assert isinstance(result.output, Claims)
    assert len(result.output.claims) == 1
    assert result.output.claims[0].locator == CandidateLocator(
        page=None, char_start=None, char_end=None
    )
    assert result.json_parse_status == "ok"
    assert result.schema_validation_status == "passed"
    assert result.schema_error_count == 0
    assert result.raw_candidate_count == 1
    assert result.schema_candidate_count == 1
    assert result.repair_attempted is False
    assert len(model.calls) == 1

    # The model never supplies the real position: evidence recomputes it.
    checked = filter_evidence(result.output, _SOURCE)
    assert checked.dropped == 0
    assert checked.output.claims[0].locator == CandidateLocator(
        page=None,
        char_start=_SOURCE.index(_EXCERPT),
        char_end=_SOURCE.index(_EXCERPT) + len(_EXCERPT),
    )


def test_claim_null_uncertainty_note_becomes_empty_string_only() -> None:
    gateway, _ = _gateway([{"claims": [_claim(uncertainty_note=None)]}])
    result = gateway.execute(_claims_context())
    assert result.ok is True
    assert result.output.claims[0].uncertainty_note == ""


@pytest.mark.parametrize(
    ("mutate", "expected_error"),
    [
        (lambda c: c.update(claim_type="承诺"), "claims[0].claim_type:literal_error"),
        (lambda c: c.update(content=""), "claims[0].content:string_too_short"),
        (lambda c: c.pop("excerpt"), "claims[0].excerpt:missing"),
        (lambda c: c.update(locator="第1段"), "claims[0].locator:model_type"),
        (lambda c: c.update(locator=["第1段"]), "claims[0].locator:model_type"),
        (lambda c: c.update(confidence="很高"), "claims[0].confidence:float_parsing"),
        (lambda c: c.update(relation_to_existing=""), "claims[0].relation_to_existing:string_too_short"),
        (lambda c: c.update(claim_id=str(uuid.uuid4())), "claims[0].<unknown_field>:extra_forbidden"),
    ],
)
def test_illegal_claim_fields_are_not_coerced_and_keep_schema_failure(
    mutate: Any, expected_error: str
) -> None:
    claim = _claim()
    mutate(claim)
    gateway, model = _gateway([{"claims": [claim]}, {"claims": [_claim()]}], max_calls=1)

    result = gateway.execute(_claims_context())

    assert result.ok is False
    assert result.output is None
    assert result.failure == FAILURE_SCHEMA
    assert result.retryable is False
    assert result.schema_validation_status == "failed"
    assert result.json_parse_status == "ok"
    assert result.schema_error_count is not None and result.schema_error_count >= 1
    assert expected_error in (result.schema_error or "")
    assert result.raw_candidate_count == 1
    assert result.schema_candidate_count is None
    assert result.primary_failure == FAILURE_SCHEMA
    assert result.repair_blocked_by == FAILURE_BUDGET
    assert result.repair_blocked_by_budget is True
    assert result.repair_attempted is True
    assert result.finish_reason is None
    assert len(model.calls) == 1
    detail = failure_detail(result, result.failure or "")
    assert detail.startswith("schema_invalid:")
    assert expected_error in detail
    assert detail.endswith("repair_blocked_by=model_call_budget_exhausted")


def test_partial_batch_with_one_invalid_claim_is_rejected_as_a_whole() -> None:
    gateway, _ = _gateway([{"claims": [_claim(), _claim(content="")]}], max_calls=1)

    result = gateway.execute(_claims_context())

    assert result.ok is False
    assert result.output is None
    assert result.candidates == ()
    assert result.raw_candidate_count == 2
    assert result.schema_candidate_count is None
    assert result.schema_error_count == 1
    assert "claims[1].content:string_too_short" in (result.schema_error or "")


def test_unknown_extra_top_level_key_is_still_rejected() -> None:
    gateway, _ = _gateway([{"claims": [_claim()], "summary": "额外字段"}], max_calls=1)

    result = gateway.execute(_claims_context())

    assert result.ok is False
    assert result.failure == FAILURE_SCHEMA
    assert result.schema_error == "<unknown_field>:extra_forbidden"
    assert result.raw_candidate_count == 1


def test_wrong_top_level_structure_is_reported_as_missing_claims() -> None:
    gateway, _ = _gateway([{"items": [_claim()]}], max_calls=1)

    result = gateway.execute(_claims_context())

    assert result.ok is False
    assert result.failure == FAILURE_SCHEMA
    assert result.json_parse_status == "ok"
    assert result.schema_validation_status == "failed"
    assert result.schema_error == "claims:missing; <unknown_field>:extra_forbidden"
    assert result.schema_error_count == 2
    assert result.raw_candidate_count is None


def test_model_supplied_source_observation_id_is_discarded_by_commitments_handler() -> None:
    version_id = uuid.uuid4()
    source = FakeCommunicationSource(
        {version_id: CommunicationVersionContext(_SOURCE, (), ())}
    )
    gateway, _ = _gateway(
        [{"claims": [_claim(source_observation_id=str(uuid.uuid4()))]}], max_calls=1
    )
    handler = make_extract_commitments_handler(source, gateway)
    job = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        task_type="extract_commitments",
        target_type="communication_version",
        target_id=version_id,
    )

    result = handler(job, {}, "", lambda: True)  # type: ignore[arg-type]

    assert result.action == "success"
    assert isinstance(result.output, Claims)
    assert result.output.claims[0].source_observation_id is None
    assert "source_observation_id" not in result.output.model_dump()["claims"][0]


def test_normalization_is_not_applied_to_material_task() -> None:
    candidate = {
        "target_item_code": "rent_monthly",
        "name": "月租金",
        "category": "cost",
        "nature": "fact",
        "value": {"text": "4500元/月", "number": 4500, "unit": "元/月"},
        "excerpt": "月租金4500元",
        "locator": None,
        "relation_to_existing": "new",
        "confidence": 0.8,
        "uncertainty_note": "",
    }
    gateway, _ = _gateway([{"candidates": [candidate]}], max_calls=1)

    result = gateway.execute(
        AgentContext(task_type="extract_material", text="材料里写月租金4500元")
    )

    assert result.ok is False
    assert result.failure == FAILURE_SCHEMA
    assert "candidates[0].locator:model_type" in (result.schema_error or "")


# --- R3/R4: failure classification and safe diagnostics -------------------


def test_invalid_json_keeps_usage_and_marks_repair_blocked_by_budget() -> None:
    gateway, model = _gateway(
        [
            ModelCallError(
                FAILURE_SCHEMA,
                tokens_in=120,
                tokens_out=41,
                latency_ms=17,
                finish_reason="stop",
                schema_error=SCHEMA_INVALID_JSON,
            )
        ],
        max_calls=1,
    )

    result = gateway.execute(_claims_context())

    assert result.ok is False
    assert result.failure == FAILURE_SCHEMA
    assert result.primary_failure == FAILURE_SCHEMA
    assert result.repair_blocked_by == FAILURE_BUDGET
    assert result.repair_blocked_by_budget is True
    assert result.repair_attempted is True
    assert result.retryable is False
    assert result.finish_reason == "stop"
    assert result.tokens_in == 120
    assert result.tokens_out == 41
    assert result.latency_ms == 17
    assert result.json_parse_status == "invalid_json"
    assert result.schema_validation_status == "not_run"
    assert result.schema_error == "invalid_json"
    assert result.schema_error_count is None
    assert result.raw_candidate_count is None
    assert result.schema_candidate_count is None
    assert len(model.calls) == 1
    assert failure_detail(result, result.failure or "") == (
        "schema_invalid:invalid_json;repair_blocked_by=model_call_budget_exhausted"
    )


def test_truncated_output_is_terminal_without_repair_call() -> None:
    gateway, model = _gateway(
        [
            ModelCallError(
                FAILURE_SCHEMA,
                tokens_in=3000,
                tokens_out=4096,
                latency_ms=8001,
                truncated=True,
                empty_content=False,
                finish_reason="length",
                schema_error=SCHEMA_OUTPUT_TRUNCATED,
            )
        ],
        max_calls=3,
    )

    result = gateway.execute(_claims_context())

    assert result.ok is False
    assert result.failure == FAILURE_SCHEMA
    assert result.retryable is False
    assert result.truncated is True
    assert result.finish_reason == "length"
    assert result.json_parse_status == "output_truncated"
    assert result.schema_validation_status == "not_run"
    assert result.schema_error == "output_truncated"
    assert result.raw_candidate_count is None
    assert result.primary_failure is None
    assert result.repair_attempted is False
    assert result.repair_blocked_by is None
    assert result.repair_blocked_by_budget is False
    assert result.tokens_in == 3000
    assert result.tokens_out == 4096
    assert len(model.calls) == 1
    assert failure_detail(result, result.failure or "") == "output_truncated"


def test_empty_content_keeps_primary_reason_when_repair_budget_is_refused() -> None:
    gateway, model = _gateway(
        [
            ModelCallError(
                FAILURE_SCHEMA,
                tokens_in=91,
                tokens_out=0,
                latency_ms=12,
                empty_content=True,
                finish_reason="stop",
                schema_error=SCHEMA_EMPTY_CONTENT,
            )
        ],
        max_calls=1,
    )

    result = gateway.execute(_claims_context())

    assert result.ok is False
    assert result.failure == FAILURE_SCHEMA
    assert result.primary_failure == FAILURE_SCHEMA
    assert result.repair_blocked_by == FAILURE_BUDGET
    assert result.repair_blocked_by_budget is True
    assert result.empty_content is True
    assert result.json_parse_status == "empty_content"
    assert result.schema_validation_status == "not_run"
    assert result.schema_error == "empty_content"
    assert result.tokens_in == 91
    assert result.tokens_out == 0
    assert result.retryable is False
    assert len(model.calls) == 1
    assert failure_detail(result, result.failure or "") == "empty_content"


def test_repair_that_runs_and_fails_again_stays_a_schema_failure() -> None:
    gateway, model = _gateway(
        [{"claims": [_claim(content="")]}, {"claims": [_claim(locator="第1段")]}],
        max_calls=2,
    )

    result = gateway.execute(_claims_context())

    assert result.ok is False
    assert result.failure == FAILURE_SCHEMA
    assert result.retryable is True
    assert result.repair_attempted is True
    assert result.repair_blocked_by is None
    assert result.repair_blocked_by_budget is False
    assert result.primary_failure is None
    assert result.schema_error == "claims[0].locator:model_type"
    assert len(model.calls) == 2


def test_invalid_json_repair_that_also_fails_stays_a_schema_failure() -> None:
    error = ModelCallError(
        FAILURE_SCHEMA,
        tokens_in=10,
        tokens_out=5,
        latency_ms=6,
        finish_reason="stop",
        schema_error=SCHEMA_INVALID_JSON,
    )
    gateway, model = _gateway([error, error], max_calls=2)

    result = gateway.execute(_claims_context())

    assert result.ok is False
    assert result.failure == FAILURE_SCHEMA
    assert result.retryable is True
    assert result.repair_attempted is True
    assert result.repair_blocked_by is None
    assert result.repair_blocked_by_budget is False
    assert result.primary_failure is None
    assert result.schema_error == "invalid_json"
    assert result.json_parse_status == "invalid_json"
    assert result.tokens_in == 20
    assert result.tokens_out == 10
    assert len(model.calls) == 2
    assert failure_detail(result, result.failure or "") == "schema_invalid:invalid_json"


class _ExhaustedBudget:
    def reserve(self) -> None:
        raise ModelCallBudgetExceeded(1, 1)


def test_pre_call_budget_exhaustion_keeps_original_budget_semantics() -> None:
    model = FakeMaterialModel([{"claims": [_claim()]}])
    gateway = AgentGateway(
        _settings(1), model, budget_factory=lambda _job: _ExhaustedBudget()
    )

    result = gateway.execute(_claims_context(), job=SimpleNamespace(id="job-1"))

    assert result.ok is False
    assert result.failure == FAILURE_BUDGET
    assert result.retryable is False
    assert result.primary_failure is None
    assert result.repair_attempted is False
    assert result.repair_blocked_by is None
    assert result.repair_blocked_by_budget is False
    assert result.json_parse_status is None
    assert result.schema_validation_status is None
    assert result.tokens_in is None
    assert result.tokens_out is None
    assert model.calls == []
    assert failure_detail(result, result.failure or "") == "model_call_budget_exhausted"


def test_non_budget_boundary_keeps_its_own_code_but_records_primary_failure() -> None:
    guard_calls = 0

    def guard(_context: AgentContext, _job: Any) -> str | None:
        nonlocal guard_calls
        guard_calls += 1
        return None if guard_calls == 1 else "authorization_invalid"

    gateway, model = _gateway(
        [{"claims": [_claim(content="")]}, {"claims": [_claim()]}],
        max_calls=2,
        request_guard=guard,
    )

    result = gateway.execute(_claims_context(), job=SimpleNamespace(id="job-1"))

    assert result.ok is False
    assert result.failure == "authorization_invalid"
    assert result.retryable is False
    assert result.primary_failure == FAILURE_SCHEMA
    assert result.schema_error == "claims[0].content:string_too_short"
    assert result.repair_attempted is True
    assert result.repair_blocked_by == "authorization_invalid"
    assert result.repair_blocked_by_budget is False
    assert len(model.calls) == 1


def test_commitments_handler_surfaces_primary_reason_and_layered_fields() -> None:
    version_id = uuid.uuid4()
    user_id = uuid.uuid4()
    source = FakeCommunicationSource(
        {
            version_id: CommunicationVersionContext(
                _SOURCE,
                (CommunicationLocator("看房记录", "定位标记"),),
                (CommunicationValueSummary("租金", "档案租金5000"),),
            )
        }
    )
    gateway, model = _gateway(
        [{"claims": [_claim(locator="第1段")]}, {"claims": [_claim()]}], max_calls=1
    )
    handler = make_extract_commitments_handler(source, gateway)
    job = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=user_id,
        task_type="extract_commitments",
        target_type="communication_version",
        target_id=version_id,
    )

    result = handler(job, {}, "", lambda: True)  # type: ignore[arg-type]

    assert result.action == "failure"
    assert result.error_code == FAILURE_SCHEMA
    assert result.last_error == (
        "schema_invalid:claims[0].locator:model_type;"
        "repair_blocked_by=model_call_budget_exhausted"
    )
    assert result.retryable is False
    assert result.finish_reason is None
    assert result.tokens_in is None
    assert result.raw_candidate_count == 1
    assert result.schema_candidate_count is None
    assert result.schema_error == "claims[0].locator:model_type"
    assert result.schema_error_count == 1
    assert result.primary_failure == FAILURE_SCHEMA
    assert result.repair_blocked_by == FAILURE_BUDGET
    assert result.repair_blocked_by_budget is True
    assert result.repair_attempted is True
    assert result.json_parse_status == "ok"
    assert result.schema_validation_status == "failed"
    assert len(model.calls) == 1


def test_audit_line_contains_layered_diagnostics_and_no_model_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    job = SimpleNamespace(id=uuid.uuid4(), task_type="extract_commitments")
    result = HandlerResult(
        action="failure",
        error_code=FAILURE_SCHEMA,
        last_error="schema_invalid:claims[2].locator:model_type;repair_blocked_by=model_call_budget_exhausted",
        retryable=False,
        model="mock-deepseek",
        prompt_version="agent4.6",
        tokens_in=731,
        tokens_out=219,
        latency_ms=177,
        finish_reason="stop",
        truncated=False,
        empty_content=False,
        raw_candidate_count=3,
        schema_candidate_count=None,
        schema_error="claims[2].locator:model_type",
        schema_error_count=1,
        primary_failure=FAILURE_SCHEMA,
        repair_blocked_by=FAILURE_BUDGET,
        repair_blocked_by_budget=True,
        repair_attempted=True,
        json_parse_status="ok",
        schema_validation_status="failed",
    )

    with caplog.at_level(logging.INFO, logger="rentmate.agent.execution"):
        _log_audit(job, result, "failed", "schema")  # type: ignore[arg-type]

    message = next(
        record.getMessage()
        for record in caplog.records
        if record.name == "rentmate.agent.execution"
    )
    payload = json.loads(message.split("agent_audit ", 1)[1])
    assert payload["stage"] == "schema"
    assert payload["error_code"] == "schema"
    assert payload["json_parse_status"] == "ok"
    assert payload["schema_validation_status"] == "failed"
    assert payload["schema_error_count"] == 1
    assert payload["schema_error"] == "claims[2].locator:model_type"
    assert payload["raw_candidate_count"] == 3
    assert payload["schema_candidate_count"] is None
    assert payload["primary_failure"] == "schema"
    assert payload["repair_attempted"] is True
    assert payload["repair_blocked_by"] == "model_call_budget_exhausted"
    assert payload["repair_blocked_by_budget"] is True
    assert payload["finish_reason"] == "stop"
    assert payload["tokens_in"] == 731
    assert payload["tokens_out"] == 219
    assert payload["latency_ms"] == 177
    assert payload["truncated"] is False
    assert payload["empty_content"] is False
    assert payload["task_type"] == "extract_commitments"
    assert payload["prompt_version"] == "agent4.6"