"""L2 excerpt checks. No database and no model call."""

import pytest

from app.modules.agent.evidence import excerpt_located, filter_evidence
from app.modules.agent.schemas import Claims, ContractItems, MaterialCandidates

_SOURCE = "现场记录：月租金4500元，可谈到4200。"


def _material(excerpt: str) -> MaterialCandidates:
    return MaterialCandidates.model_validate(
        {
            "candidates": [
                {
                    "target_item_code": "rent_monthly",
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
            ]
        }
    )


def _claim(excerpt: str) -> dict[str, object]:
    return {
        "claim_type": "commitment",
        "content": "可谈到 4200",
        "excerpt": excerpt,
        "locator": {},
        "relation_to_existing": "uncertain",
        "confidence": 0.4,
        "uncertainty_note": "",
    }


def _contract(found: bool, excerpt: str | None) -> ContractItems:
    items: list[dict[str, object]] = []
    for index in range(10):
        if index == 0:
            items.append(
                {
                    "item_code": "rent",
                    "found": found,
                    "excerpt": excerpt,
                    "locator": {"page": 1} if found else None,
                    "value_hint": "4500" if found else None,
                }
            )
        else:
            items.append({"item_code": f"item-{index}", "found": False})
    return ContractItems.model_validate({"items": items})


def test_exact_excerpt_is_kept() -> None:
    result = filter_evidence(_material("月租金4500元"), _SOURCE)
    assert result.dropped == 0
    assert isinstance(result.output, MaterialCandidates)
    assert result.output.candidates[0].excerpt == "月租金4500元"


def test_missing_excerpt_is_dropped() -> None:
    result = filter_evidence(_material("月租金4600元"), _SOURCE)
    assert result.dropped == 1
    assert isinstance(result.output, MaterialCandidates)
    assert result.output.candidates == []


def test_partial_claim_list_keeps_only_located_excerpts() -> None:
    parsed = Claims.model_validate(
        {"claims": [_claim("可谈到4200"), _claim("业主同意免租三个月")]}
    )
    result = filter_evidence(parsed, _SOURCE)
    assert result.dropped == 1
    assert isinstance(result.output, Claims)
    assert [item.excerpt for item in result.output.claims] == ["可谈到4200"]


def test_empty_lists_stay_valid() -> None:
    material = filter_evidence(MaterialCandidates(candidates=[]), _SOURCE)
    claims = filter_evidence(Claims(claims=[]), _SOURCE)
    assert material.dropped == 0
    assert isinstance(material.output, MaterialCandidates)
    assert material.output.candidates == []
    assert claims.dropped == 0
    assert isinstance(claims.output, Claims)
    assert claims.output.claims == []


def test_contract_found_false_is_kept_without_an_excerpt() -> None:
    result = filter_evidence(_contract(False, None), _SOURCE)
    assert result.dropped == 0
    assert isinstance(result.output, ContractItems)
    assert len(result.output.items) == 10
    assert result.output.items[0].found is False
    assert result.output.items[0].excerpt is None


def test_contract_excerpt_missing_from_source_clears_that_item() -> None:
    result = filter_evidence(_contract(True, "并不存在的条款"), _SOURCE)
    assert result.dropped == 1
    assert isinstance(result.output, ContractItems)
    assert len(result.output.items) == 10
    assert result.output.items[0].found is False
    assert result.output.items[0].excerpt is None
    assert result.output.items[0].item_code == "rent"
    assert result.output.items[1].item_code == "item-1"


def test_only_whitespace_is_ignored_for_evidence() -> None:
    assert excerpt_located(_SOURCE, "  月租金4500元\n") is True
    assert excerpt_located(_SOURCE, "月租金 4500元") is True
    assert excerpt_located(_SOURCE, "月租金\t4500元") is True
    assert excerpt_located(_SOURCE, "月租金\n4500元") is True
    assert excerpt_located(_SOURCE, "月租金   4500元") is True
    assert excerpt_located(_SOURCE, "   ") is False
    padded = filter_evidence(_material("  月租金4500元\n"), _SOURCE)
    assert padded.dropped == 0
    spaced = filter_evidence(_material("月租金 4500元"), _SOURCE)
    assert spaced.dropped == 0


def test_non_whitespace_differences_are_still_rejected() -> None:
    # Digits, words, punctuation, order, extra/missing characters and
    # full-width forms must never be normalized away.
    assert excerpt_located(_SOURCE, "月租金4600元") is False
    assert excerpt_located(_SOURCE, "月租金，4500元") is False
    assert excerpt_located(_SOURCE, "元月租4500") is False
    assert excerpt_located(_SOURCE, "月租金4500元整") is False
    assert excerpt_located(_SOURCE, "月租金450元") is False
    assert excerpt_located(_SOURCE, "月租金４５００元") is False
    assert filter_evidence(_material("月租金4600元"), _SOURCE).dropped == 1
    assert filter_evidence(_material("月租金４５００元"), _SOURCE).dropped == 1


@pytest.mark.parametrize(
    ("source", "excerpt", "expected"),
    [
        ("月租 5000 元", "月租5000元", True),
        ("押金 5000 元", "押金6000元", False),
        ("租期一年", "租期两年", False),
        ("含物业费", "含物业费及水费", False),
        ("月租5000元", "元月租5000", False),
    ],
)
def test_w7b1_whitespace_rule_examples(
    source: str,
    excerpt: str,
    expected: bool,
) -> None:
    assert excerpt_located(source, excerpt) is expected
