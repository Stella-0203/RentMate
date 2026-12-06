"""Prompt files and stage-3 output models. No live model and no job rows."""

import pytest
from pydantic import ValidationError

from app.core.settings import Settings
from app.modules.agent.gateway import AgentGateway, FakeMaterialModel
from app.modules.agent.llm import CALL_TIMEOUT_SECONDS, FAILURE_UNSUPPORTED, AgentContext
from app.modules.agent.prompting import (
    PROMPT_VERSION,
    UnknownPrompt,
    compose_context_text,
    load_prompt,
)
from app.modules.agent.schemas import Claims, ContractItems, MaterialCandidates

_DATABASE_URL = "postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate"

_TASKS = (
    "extract_material",
    "extract_commitments",
    "organize_observation",
    "extract_contract_items",
)

_TASK_MARKERS = {
    "extract_material": "材料信息提取",
    "extract_commitments": "沟通承诺提取",
    "organize_observation": "看房观察整理",
    "extract_contract_items": "合同十项检索",
}


def test_each_registered_task_loads_its_own_prompt() -> None:
    seen: dict[str, str] = {}
    for task_type in _TASKS:
        text = load_prompt(task_type)
        assert _TASK_MARKERS[task_type] in text
        assert "【调用方输入】" in text
        seen[task_type] = text
    assert len(set(seen.values())) == 4


def test_prompt_version_is_readable() -> None:
    assert isinstance(PROMPT_VERSION, str)
    assert PROMPT_VERSION == "agent4.5"


def test_compose_places_prompt_before_caller_text() -> None:
    caller = "这里是调用方给出的材料全文"
    text = compose_context_text("extract_material", caller)
    prompt = load_prompt("extract_material").rstrip("\n")
    assert text.startswith(f"prompt_version: {PROMPT_VERSION}\n")
    assert prompt in text
    assert text.index(prompt) < text.index(caller)
    assert text.rsplit("【调用方输入】\n", maxsplit=1)[1] == caller


@pytest.mark.parametrize(
    "task_type",
    ["summarize_comparison", "suggest_issues", "cleanup_material_file", "../extract_material.md", ""],
)
def test_unregistered_task_type_is_rejected(task_type: str) -> None:
    with pytest.raises(UnknownPrompt, match="unknown prompt task type"):
        load_prompt(task_type)
    with pytest.raises(UnknownPrompt):
        compose_context_text(task_type, "不应读取文件")


def test_claim_example_passes() -> None:
    parsed = Claims.model_validate(
        {
            "claims": [
                {
                    "claim_type": "commitment",
                    "content": "可谈到 4200",
                    "excerpt": "中介说可以谈到 4200",
                    "locator": {"char_start": 0, "char_end": 12},
                    "relation_to_existing": "可能低于现有租金",
                    "confidence": 0.4,
                    "uncertainty_note": "只是口头说法",
                }
            ]
        }
    )
    assert parsed.claims[0].claim_type == "commitment"
    assert parsed.claims[0].relation_to_existing == "可能低于现有租金"


def test_claim_rejects_missing_field_and_unknown_type() -> None:
    with pytest.raises(ValidationError):
        Claims.model_validate(
            {
                "claims": [
                    {
                        "claim_type": "commitment",
                        "content": "可谈到 4200",
                        "locator": {},
                        "relation_to_existing": "建议",
                        "confidence": 0.4,
                        "uncertainty_note": "",
                    }
                ]
            }
        )
    with pytest.raises(ValidationError):
        Claims.model_validate(
            {
                "claims": [
                    {
                        "claim_type": "信息",
                        "content": "采光一般",
                        "excerpt": "采光一般",
                        "locator": {},
                        "relation_to_existing": "建议",
                        "confidence": 0.2,
                        "uncertainty_note": "",
                    }
                ]
            }
        )


def _contract_item(code: str, *, found: bool, excerpt: str | None) -> dict[str, object]:
    return {
        "item_code": code,
        "found": found,
        "excerpt": excerpt,
        "locator": None,
        "value_hint": None,
    }


def _ten_items() -> list[dict[str, object]]:
    return [
        _contract_item(f"item-{index}", found=index == 1, excerpt="租金每月 4500 元" if index == 1 else None)
        for index in range(1, 11)
    ]


def test_contract_items_require_exactly_ten() -> None:
    parsed = ContractItems.model_validate({"items": _ten_items()})
    assert len(parsed.items) == 10
    assert parsed.items[0].found is True
    assert parsed.items[0].excerpt == "租金每月 4500 元"
    with pytest.raises(ValidationError):
        ContractItems.model_validate({"items": _ten_items()[:9]})
    with pytest.raises(ValidationError):
        ContractItems.model_validate({"items": _ten_items() + [_contract_item("item-11", found=False, excerpt=None)]})


def test_found_false_rejects_an_excerpt() -> None:
    items = _ten_items()
    items[3] = _contract_item("item-4", found=False, excerpt="合同里没有这句话")
    with pytest.raises(ValidationError):
        ContractItems.model_validate({"items": items})


def test_found_true_requires_an_excerpt() -> None:
    items = _ten_items()
    items[2] = _contract_item("item-3", found=True, excerpt=None)
    with pytest.raises(ValidationError):
        ContractItems.model_validate({"items": items})
    items[2] = _contract_item("item-3", found=True, excerpt="   ")
    with pytest.raises(ValidationError):
        ContractItems.model_validate({"items": items})


def test_existing_material_candidate_still_validates() -> None:
    parsed = MaterialCandidates.model_validate(
        {
            "candidates": [
                {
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
            ]
        }
    )
    assert parsed.candidates[0].condition_label is None


def test_material_prompt_declares_top_level_candidates_and_required_fields() -> None:
    prompt = load_prompt("extract_material")
    assert "顶层键必须是 `candidates`" in prompt
    assert '{"candidates": [ ... ]}' in prompt
    for field in (
        "target_item_code",
        "name",
        "category",
        "nature",
        "value",
        "excerpt",
        "locator",
        "relation_to_existing",
        "confidence",
        "uncertainty_note",
        "condition_label",
    ):
        assert field in prompt
    # The prompt must keep the evidence rule explicit.
    assert "必须来自材料原文" in prompt
    assert "不得新增、改名或省略必填字段" in prompt
    assert "最短完整片段" in prompt
    assert "逐字保留" in prompt
    assert "不得自行发明" in prompt
    assert "字段职责与证据边界" in prompt
    assert "不要把 `condition_label` 的内容重复写进 `value.text`" in prompt
    assert "独立事实分别输出 candidate" in prompt
    assert "同一个正式 item_code 可以出现多次" in prompt
    assert "不得包含相邻的无关事实" in prompt
    assert "租金按月支付" in prompt
    assert "每日按应付租金的 0.05%" in prompt


def test_material_prompt_still_runs_through_the_gateway() -> None:
    caller = "材料里写月租金4500元"
    text = compose_context_text("extract_material", caller)
    model = FakeMaterialModel(
        [
            {
                "candidates": [
                    {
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
                ]
            }
        ]
    )
    gateway = AgentGateway(
        Settings(
            _env_file=None,
            database_url=_DATABASE_URL,
            llm_enabled=True,
            llm_api_key="test-key",
            llm_model="fake-model",
        ),
        model,
    )
    result = gateway.execute(AgentContext(task_type="extract_material", text=text))
    assert result.ok is True
    assert result.candidates[0].target_item_code == "rent_monthly"
    assert model.calls == [(None, CALL_TIMEOUT_SECONDS)]

    other = compose_context_text("extract_commitments", "版本全文")
    blocked = gateway.execute(AgentContext(task_type="summarize_comparison", text=other))
    assert blocked.ok is False
    assert blocked.failure == FAILURE_UNSUPPORTED
    assert model.calls == [(None, CALL_TIMEOUT_SECONDS)]


def test_claim_prompts_declare_optional_alignment_hints_and_no_guessing() -> None:
    for task_type in ("extract_commitments", "organize_observation"):
        text = load_prompt(task_type)
        for field in ("target_item_code", "target_item_name", "condition_label"):
            assert field in text
        assert "留空" in text
        assert "不得猜测" in text or "不要猜测" in text
        assert "不得自行决定" in text
        assert "information_item" in text
        assert "不是已确认事实" in text


def test_claim_example_accepts_alignment_hints() -> None:
    parsed = Claims.model_validate(
        {
            "claims": [
                {
                    "claim_type": "commitment",
                    "content": "月租 4200",
                    "excerpt": "可以谈到 4200",
                    "locator": {},
                    "relation_to_existing": "new",
                    "confidence": 0.6,
                    "uncertainty_note": "",
                    "target_item_code": "rent_monthly",
                    "target_item_name": "月租金",
                    "condition_label": "整租",
                }
            ]
        }
    )
    claim = parsed.claims[0]
    assert claim.target_item_code == "rent_monthly"
    assert claim.target_item_name == "月租金"
    assert claim.condition_label == "整租"
