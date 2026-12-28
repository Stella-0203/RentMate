"""P3.2-B-R2 R5/R6: safe diagnostic paths and whitespace-only Claim rejection.

No network and no database are used in this module.
"""

import json
import logging
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from app.core.settings import Settings
from app.modules.agent.commitments import (
    CommunicationVersionContext,
    FakeCommunicationSource,
    make_extract_commitments_handler,
)
from app.modules.agent.execution import _log_audit, failure_detail
from app.modules.agent.gateway import (
    AgentGateway,
    FakeMaterialModel,
    _schema_note,
    _validation_details,
)
from app.modules.agent.llm import FAILURE_SCHEMA, AgentContext
from app.modules.agent.schemas import Claim, Claims, ContractItems, MaterialCandidates

_DATABASE_URL = "postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate"
_SECRET_FIELD = "SYNTHETIC_PRIVATE_TEXT_Z9Q"
_SECRET_VALUE = "SYNTHETIC_SECRET_VALUE_K7W"
_SOURCE = "看房记录：卧室窗户关紧后还能感觉到漏风，需要进一步确认。"
_EXCERPT = "卧室窗户关紧后还能感觉到漏风"


def _settings(max_calls: int = 1) -> Settings:
    return Settings(
        _env_file=None,
        database_url=_DATABASE_URL,
        llm_enabled=True,
        llm_api_key="test-key",
        llm_model="fake-model",
        llm_max_calls_per_job=max_calls,
    )


def _gateway(
    steps: list[Any], max_calls: int = 1
) -> tuple[AgentGateway, FakeMaterialModel]:
    model = FakeMaterialModel(steps)
    return AgentGateway(_settings(max_calls), model), model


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


def _material_candidate(**overrides: Any) -> dict[str, Any]:
    candidate: dict[str, Any] = {
        "target_item_code": "rent_monthly",
        "name": "月租金",
        "category": "cost",
        "nature": "fact",
        "value": {"text": "4500元/月", "number": 4500, "unit": "元/月"},
        "excerpt": "月租金4500元",
        "locator": {"page": None, "char_start": None, "char_end": None},
        "relation_to_existing": "new",
        "confidence": 0.8,
        "uncertainty_note": "",
    }
    candidate.update(overrides)
    return candidate


def _ten_contract_items() -> list[dict[str, Any]]:
    return [
        {
            "item_code": code,
            "found": False,
            "excerpt": None,
            "locator": None,
            "value_hint": None,
        }
        for code in (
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
        )
    ]


# --- R5: allowlisted diagnostic paths -------------------------------------


def test_unknown_claim_field_is_placeholder_in_schema_error_and_failure_detail() -> None:
    bad = _claim(**{_SECRET_FIELD: _SECRET_VALUE})
    gateway, model = _gateway([{"claims": [bad]}], max_calls=1)

    result = gateway.execute(_claims_context())

    assert result.ok is False
    assert result.failure == FAILURE_SCHEMA
    assert result.schema_error == "claims[0].<unknown_field>:extra_forbidden"
    assert result.schema_error_count == 1
    detail = failure_detail(result, result.failure or "")
    assert detail == (
        "schema_invalid:claims[0].<unknown_field>:extra_forbidden;"
        "repair_blocked_by=model_call_budget_exhausted"
    )
    assert _SECRET_FIELD not in (result.schema_error or "")
    assert _SECRET_FIELD not in detail
    assert _SECRET_VALUE not in (result.schema_error or "")
    assert _SECRET_VALUE not in detail
    assert len(model.calls) == 1


def test_unknown_field_never_enters_repair_prompt() -> None:
    bad = _claim(**{_SECRET_FIELD: _SECRET_VALUE})
    gateway, model = _gateway([{"claims": [bad]}, {"claims": [_claim()]}], max_calls=2)

    result = gateway.execute(_claims_context())

    assert result.ok is True
    assert len(model.calls) == 2
    repair_prompt = model.calls[1][0] or ""
    assert "claims[0].<unknown_field>:extra_forbidden" in repair_prompt
    assert _SECRET_FIELD not in repair_prompt
    assert _SECRET_VALUE not in repair_prompt
    assert _SOURCE not in repair_prompt


def test_unknown_field_never_enters_handler_last_error_or_audit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    version_id = uuid.uuid4()
    source = FakeCommunicationSource(
        {version_id: CommunicationVersionContext(_SOURCE, (), ())}
    )
    bad = _claim(**{_SECRET_FIELD: _SECRET_VALUE})
    gateway, model = _gateway([{"claims": [bad]}], max_calls=1)
    handler = make_extract_commitments_handler(source, gateway)
    job = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        task_type="extract_commitments",
        target_type="communication_version",
        target_id=version_id,
    )

    with caplog.at_level(logging.INFO, logger="rentmate.agent.execution"):
        result = handler(job, {}, "", lambda: True)  # type: ignore[arg-type]
        _log_audit(job, result, "failed", "schema")  # type: ignore[arg-type]

    assert result.action == "failure"
    assert result.last_error == (
        "schema_invalid:claims[0].<unknown_field>:extra_forbidden;"
        "repair_blocked_by=model_call_budget_exhausted"
    )
    assert _SECRET_FIELD not in result.last_error
    assert _SECRET_VALUE not in result.last_error
    assert len(model.calls) == 1
    messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "rentmate.agent.execution"
    ]
    assert messages
    message = "\n".join(messages)
    assert _SECRET_FIELD not in message
    assert _SECRET_VALUE not in message
    payload = json.loads(message.split("agent_audit ", 1)[1])
    assert payload["schema_error"] == "claims[0].<unknown_field>:extra_forbidden"
    assert payload["error_code"] == "schema"


def test_unknown_top_level_and_nested_locator_fields_are_placeholders() -> None:
    gateway, _ = _gateway(
        [{"claims": [_claim()], _SECRET_FIELD: _SECRET_VALUE}], max_calls=1
    )
    top = gateway.execute(_claims_context())
    assert top.schema_error == "<unknown_field>:extra_forbidden"
    assert _SECRET_FIELD not in (top.schema_error or "")
    assert _SECRET_VALUE not in (top.schema_error or "")

    nested_claim = _claim()
    nested_claim["locator"] = {
        "page": None,
        "char_start": None,
        "char_end": None,
        _SECRET_FIELD: _SECRET_VALUE,
    }
    gateway, _ = _gateway([{"claims": [nested_claim]}], max_calls=1)
    nested = gateway.execute(_claims_context())
    assert nested.schema_error == (
        "claims[0].locator.<unknown_field>:extra_forbidden"
    )
    assert _SECRET_FIELD not in (nested.schema_error or "")
    assert _SECRET_VALUE not in (nested.schema_error or "")


def test_unknown_fields_in_material_and_contract_schemas_are_placeholders() -> None:
    candidate = _material_candidate(**{_SECRET_FIELD: _SECRET_VALUE})
    gateway, _ = _gateway([{"candidates": [candidate]}], max_calls=1)
    material = gateway.execute(
        AgentContext(task_type="extract_material", text="月租金4500元")
    )
    assert material.schema_error == "candidates[0].<unknown_field>:extra_forbidden"

    items = _ten_contract_items()
    items[0][_SECRET_FIELD] = _SECRET_VALUE
    gateway, _ = _gateway([{"items": items}], max_calls=1)
    contract = gateway.execute(
        AgentContext(task_type="extract_contract_items", text="租赁合同")
    )
    assert "items[0].<unknown_field>:extra_forbidden" in (
        contract.schema_error or ""
    )
    for value in (material.schema_error, contract.schema_error):
        assert _SECRET_FIELD not in (value or "")
        assert _SECRET_VALUE not in (value or "")


def test_known_fields_and_array_indexes_keep_precise_diagnostics() -> None:
    claims = [_claim(), _claim(), _claim(locator="第1段")]
    gateway, _ = _gateway([{"claims": claims}], max_calls=1)

    result = gateway.execute(_claims_context())

    assert result.schema_error == "claims[2].locator:model_type"
    assert result.schema_error_count == 1


def test_schema_error_summary_stays_bounded_with_many_unknown_fields() -> None:
    extras = {f"{_SECRET_FIELD}_{index}": _SECRET_VALUE for index in range(8)}
    bad = _claim(**extras)
    gateway, _ = _gateway([{"claims": [bad]}], max_calls=1)

    result = gateway.execute(_claims_context())

    summary = result.schema_error or ""
    assert result.schema_error_count == 8
    assert len(summary) <= 240
    assert summary.count("<unknown_field>") == 5
    assert "+3 more" in summary
    assert _SECRET_FIELD not in summary
    assert _SECRET_VALUE not in summary


def test_direct_validation_helpers_sanitize_unknown_fields() -> None:
    with pytest.raises(ValidationError) as caught:
        Claims.model_validate(
            {"claims": [_claim(**{_SECRET_FIELD: _SECRET_VALUE})]}
        )
    summary, count = _validation_details(caught.value, Claims)
    assert summary == "claims[0].<unknown_field>:extra_forbidden"
    assert count == 1
    note = _schema_note(caught.value, Claims)
    assert "<unknown_field>" in note
    assert _SECRET_FIELD not in note
    assert _SECRET_VALUE not in note
    assert len(note) <= 240


# --- R6: whitespace-only Claim semantic fields ----------------------------

_WHITESPACE_VALUES = [" ", "   ", "\t", "\n", "\r\n", "\u3000", " \t\n\r\u3000"]


@pytest.mark.parametrize(
    "field", ["content", "excerpt", "relation_to_existing"]
)
@pytest.mark.parametrize("blank", _WHITESPACE_VALUES)
def test_claim_rejects_whitespace_only_semantic_fields(
    field: str, blank: str
) -> None:
    claim = _claim(**{field: blank})
    with pytest.raises(ValidationError) as caught:
        Claims.model_validate({"claims": [claim]})
    summary, count = _validation_details(caught.value, Claims)
    assert summary == f"claims[0].{field}:value_error"
    assert count == 1


def test_gateway_rejects_whitespace_only_claim_batch_as_a_whole() -> None:
    claims = [_claim(), _claim(content=" \t\n", locator=None)]
    gateway, model = _gateway([{"claims": claims}], max_calls=1)

    result = gateway.execute(_claims_context())

    assert result.ok is False
    assert result.output is None
    assert result.schema_error == "claims[1].content:value_error"
    assert result.schema_error_count == 1
    assert result.raw_candidate_count == 2
    assert result.schema_candidate_count is None
    assert result.repair_blocked_by_budget is True
    assert len(model.calls) == 1


def test_valid_claim_text_is_preserved_without_stripping() -> None:
    claim = Claim(
        claim_type="condition",
        content="  正常描述文本  ",
        excerpt="  原始摘录内容  ",
        locator={"page": None, "char_start": None, "char_end": None},
        relation_to_existing="  new  ",
        confidence=0.7,
        uncertainty_note=" \t\n ",
        target_item_code="",
        target_item_name=None,
        condition_label="   ",
    )
    assert claim.content == "  正常描述文本  "
    assert claim.excerpt == "  原始摘录内容  "
    assert claim.relation_to_existing == "  new  "
    assert claim.uncertainty_note == " \t\n "
    assert claim.target_item_code == ""
    assert claim.target_item_name is None
    assert claim.condition_label == "   "


def test_normal_claim_and_blank_optional_fields_remain_accepted() -> None:
    parsed = Claims.model_validate(
        {
            "claims": [
                _claim(
                    uncertainty_note="",
                    target_item_code="",
                    target_item_name="",
                    condition_label="",
                )
            ]
        }
    )
    assert len(parsed.claims) == 1
    assert parsed.claims[0].content == "卧室窗户关闭后仍有轻微漏风"


def test_non_claim_schemas_keep_their_own_optional_blank_semantics() -> None:
    assert MaterialCandidates.model_validate(
        {"candidates": [_material_candidate(uncertainty_note="  ")]}
    ).candidates[0].uncertainty_note == "  "
    items = _ten_contract_items()
    assert len(ContractItems.model_validate({"items": items}).items) == 10