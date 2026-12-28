"""Deterministic source locator verification for agent evidence (pure tests)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.modules.agent.evidence import (
    excerpt_located,
    filter_evidence,
    locate_span,
    resolve_locator,
)
from app.modules.agent.schemas import (
    CandidateLocator,
    Claims,
    MaterialCandidates,
)

_REPO = Path(__file__).resolve().parents[2]
_REPORT30_EVIDENCE = _REPO / "data" / "tmp" / "p3-2b-real-acceptance-20261228"


def _material(excerpt: str, locator: dict[str, object] | None = None) -> MaterialCandidates:
    return MaterialCandidates.model_validate(
        {
            "candidates": [
                {
                    "target_item_code": "rent_monthly",
                    "name": "月租金",
                    "category": "cost",
                    "nature": "fact",
                    "value": {"number": 4200, "unit": "元/月"},
                    "excerpt": excerpt,
                    "locator": {"page": 2, "char_start": 999, "char_end": 1005}
                    if locator is None
                    else locator,
                    "relation_to_existing": "new",
                    "confidence": 0.8,
                    "uncertainty_note": "",
                }
            ]
        }
    )


def _claims(excerpt: str, locator: dict[str, object] | None = None) -> Claims:
    return Claims.model_validate(
        {
            "claims": [
                {
                    "claim_type": "condition",
                    "content": excerpt,
                    "excerpt": excerpt,
                    "locator": {} if locator is None else locator,
                    "relation_to_existing": "uncertain",
                    "confidence": 0.5,
                    "uncertainty_note": "",
                }
            ]
        }
    )


def test_unique_exact_excerpt_recomputes_offsets_ignoring_model_values() -> None:
    source = "房源说明：月租金4200元，押一付三。"
    result = filter_evidence(_material("月租金4200元"), source)
    assert result.dropped == 0
    assert isinstance(result.output, MaterialCandidates)
    locator = result.output.candidates[0].locator
    start = source.index("月租金4200元")
    assert locator.page == 2
    assert (locator.char_start, locator.char_end) == (start, start + len("月租金4200元"))
    assert source[locator.char_start : locator.char_end] == "月租金4200元"


def test_wrong_offset_and_wrong_span_are_replaced() -> None:
    source = "甲：月租金4200元。乙：押一付三。"
    wrong_offset = _material("押一付三", {"page": 1, "char_start": 0, "char_end": 4})
    got_offset = filter_evidence(wrong_offset, source)
    assert isinstance(got_offset.output, MaterialCandidates)
    loc = got_offset.output.candidates[0].locator
    assert (loc.char_start, loc.char_end) == (13, 17)
    assert loc.page == 1

    wrong_span = _material("月租金4200元", {"page": 1, "char_start": 2, "char_end": 20})
    got_span = filter_evidence(wrong_span, source)
    assert isinstance(got_span.output, MaterialCandidates)
    loc = got_span.output.candidates[0].locator
    assert (loc.char_start, loc.char_end) == (2, 10)
    assert source[loc.char_start : loc.char_end] == "月租金4200元"


def test_missing_excerpt_is_dropped_and_empty_excerpt_is_rejected() -> None:
    result = filter_evidence(_material("不存在的内容"), "材料原文。")
    assert result.dropped == 1
    assert isinstance(result.output, MaterialCandidates)
    assert result.output.candidates == []
    assert excerpt_located("材料原文", "   ") is False
    assert locate_span("材料原文", "   ") is None


def test_duplicate_excerpt_never_picks_first_occurrence() -> None:
    source = "第一处：月租金4200元；第二处：月租金4200元；结束。"
    result = filter_evidence(
        _material("月租金4200元", {"page": 3, "char_start": 0, "char_end": 8}),
        source,
    )
    assert result.dropped == 0
    assert isinstance(result.output, MaterialCandidates)
    locator = result.output.candidates[0].locator
    assert locator.page == 3
    assert locator.char_start is None and locator.char_end is None
    # The required locator object is preserved.
    assert locator.model_dump() == {"page": 3, "char_start": None, "char_end": None}

    # A model offset that exactly delimits one real occurrence is verified and kept.
    second = source.rindex("月租金4200元")
    kept = filter_evidence(
        _material(
            "月租金4200元",
            {"page": 3, "char_start": second, "char_end": second + len("月租金4200元")},
        ),
        source,
    )
    assert isinstance(kept.output, MaterialCandidates)
    verified = kept.output.candidates[0].locator
    assert (verified.char_start, verified.char_end) == (
        second,
        second + len("月租金4200元"),
    )

    # A model offset pointing off any occurrence is cleared for whitespace variants too.
    ws_source = "甲 月 租 金 4200 元 乙 月 租 金 4200 元"
    ws = filter_evidence(
        _material("月租金4200元", {"page": 4, "char_start": 0, "char_end": 8}),
        ws_source,
    )
    assert isinstance(ws.output, MaterialCandidates)
    assert ws.output.candidates[0].locator.char_start is None
    assert ws.output.candidates[0].locator.char_end is None
    assert ws.output.candidates[0].locator.page == 4


def test_whitespace_formatting_is_tolerated_and_mapped_to_original_offsets() -> None:
    source = "说明\n\n  月租\t5000   元\n押金 一个月"
    excerpt = "月租5000元"
    assert excerpt_located(source, "  月租 5000元\n")
    result = filter_evidence(_material(excerpt, {}), source)
    assert result.dropped == 0
    assert isinstance(result.output, MaterialCandidates)
    locator = result.output.candidates[0].locator
    assert source[locator.char_start : locator.char_end] == "月租\t5000   元"
    assert locator.char_start == source.index("月租")
    assert locator.char_end == source.index("元") + 1
    assert locator.page is None


def test_crlf_and_lf_sources_map_to_real_source_boundaries() -> None:
    text = "第一行\n第二行：月租金4200元\n第三行"
    crlf = text.replace("\n", "\r\n")
    excerpt_lf = "月租金4200元"
    assert excerpt_located(crlf, excerpt_lf)
    # Exact single-line excerpt matches identically in both forms.
    span_lf = locate_span(text, excerpt_lf)
    span_crlf = locate_span(crlf, excerpt_lf)
    assert span_lf is not None and span_crlf is not None
    assert text[span_lf.start : span_lf.end] == excerpt_lf
    assert crlf[span_crlf.start : span_crlf.end] == excerpt_lf
    assert span_lf.start == text.index(excerpt_lf)
    assert span_crlf.start == crlf.index(excerpt_lf)

    # Cross-line excerpt: LF excerpt against CRLF source is mapped including CRLF.
    cross_lf = "第二行：月租金4200元\n第三行"
    cross_source = crlf
    result = filter_evidence(_material(cross_lf, {"page": 1, "char_start": 0, "char_end": 2}), cross_source)
    assert result.dropped == 0
    assert isinstance(result.output, MaterialCandidates)
    loc = result.output.candidates[0].locator
    assert cross_source[loc.char_start : loc.char_end] == "第二行：月租金4200元\r\n第三行"
    assert cross_source[loc.char_start : loc.char_end].replace("\r\n", "\n") == cross_lf

    # CRLF excerpt against LF source maps back to LF original offsets.
    cross_crlf = cross_lf.replace("\n", "\r\n")
    result2 = filter_evidence(_material(cross_crlf, {}), text)
    assert result2.dropped == 0
    assert isinstance(result2.output, MaterialCandidates)
    loc2 = result2.output.candidates[0].locator
    assert text[loc2.char_start : loc2.char_end] == cross_lf


def test_unicode_and_frontend_utf16_boundary() -> None:
    source = "😀标题\t月租金 4200元，押一付三。"
    excerpt = "月租金4200元"
    assert excerpt_located(source, excerpt)
    result = filter_evidence(_material(excerpt), source)
    assert isinstance(result.output, MaterialCandidates)
    locator = result.output.candidates[0].locator
    assert locator.char_start is not None and locator.char_end is not None
    # Python offsets are Unicode code point offsets.
    assert source[locator.char_start : locator.char_end] == "月租金 4200元"
    assert locator.char_start == source.index("月租金")

    # JavaScript string slicing uses UTF-16 code units: convert before slicing.
    utf16_source = source.encode("utf-16-le")
    utf16_start = len(source[: locator.char_start].encode("utf-16-le")) // 2
    utf16_end = len(source[: locator.char_end].encode("utf-16-le")) // 2
    frontend_slice = utf16_source[utf16_start * 2 : utf16_end * 2].decode("utf-16-le")
    assert frontend_slice == "月租金 4200元"
    # The non-BMP prefix makes the two coordinate systems differ.
    assert utf16_start != locator.char_start
    assert utf16_end - utf16_start == len("月租金 4200元".encode("utf-16-le")) // 2


def test_claims_and_contracts_reuse_the_same_verification() -> None:
    source = "沟通：业主同意月租 4200 元，押一付三。"
    result = filter_evidence(_claims("业主同意月租4200元", {"char_start": 99, "char_end": 120}), source)
    assert result.dropped == 0
    assert isinstance(result.output, Claims)
    loc = result.output.claims[0].locator
    assert source[loc.char_start : loc.char_end] == "业主同意月租 4200 元"

    contract = {
        "items": [
            {"item_code": "rent", "found": True, "excerpt": "月租 4200 元", "locator": {"page": 5, "char_start": 1, "char_end": 2}},
            *({"item_code": f"item-{i}", "found": False} for i in range(9)),
        ]
    }
    from app.modules.agent.schemas import ContractItems

    items = ContractItems.model_validate(contract)
    result2 = filter_evidence(items, source)
    assert isinstance(result2.output, ContractItems)
    first = result2.output.items[0]
    assert first.locator is not None
    assert first.locator.page == 5
    assert source[first.locator.char_start : first.locator.char_end] == "月租 4200 元"
    assert result2.output.items[1].locator is None


def test_preserve_locators_is_used_when_handler_verified_a_narrower_source() -> None:
    source = "较早观察。较晚观察：月租金4200元"
    locator = CandidateLocator(page=1, char_start=5, char_end=13)
    result = filter_evidence(_claims("月租金4200元", {"page": 1, "char_start": 5, "char_end": 13}), source, preserve_locators=True)
    assert isinstance(result.output, Claims)
    assert result.output.claims[0].locator == locator


@pytest.mark.skipif(
    not (_REPORT30_EVIDENCE / "api" / "items_after_extract.json").is_file(),
    reason="report 30 acceptance evidence is not present",
)
def test_report30_synthetic_material_and_15_candidates_regression() -> None:
    text = (
        _REPORT30_EVIDENCE / "files" / "P3.2-B_DeepSeek官方材料提取验收.txt"
    ).read_text(encoding="utf-8")
    items = json.loads(
        (_REPORT30_EVIDENCE / "api" / "items_after_extract.json").read_text(
            encoding="utf-8"
        )
    )["item_details"]
    candidates = []
    for item in items:
        assertion = item["assertions"][0]
        value: dict[str, object] = {}
        if item.get("value_text") is not None:
            value["text"] = item["value_text"]
        if item.get("value_number") is not None:
            value["number"] = item["value_number"]
        if item.get("value_unit") is not None:
            value["unit"] = item["value_unit"]
        candidates.append(
            {
                "target_item_code": item["item_code"],
                "name": item["name"],
                "category": item["category"],
                "nature": item["nature"],
                "value": value,
                "excerpt": assertion["excerpt"],
                "locator": assertion["locator"],
                "relation_to_existing": "new",
                "confidence": 0.8,
                "uncertainty_note": "",
            }
        )
    result = filter_evidence(MaterialCandidates.model_validate({"candidates": candidates}), text)
    assert result.dropped == 0
    assert isinstance(result.output, MaterialCandidates)
    assert len(result.output.candidates) == 15
    old_mismatch = 0
    for item, candidate in zip(items, result.output.candidates):
        assertion = item["assertions"][0]
        excerpt = candidate.excerpt
        occurrences = [
            index
            for index in range(len(text))
            if text.startswith(excerpt, index)
        ]
        assert len(occurrences) == 1, excerpt
        expected_start = occurrences[0]
        expected_end = expected_start + len(excerpt)
        old = assertion["locator"]
        if (old.get("char_start"), old.get("char_end")) != (expected_start, expected_end):
            old_mismatch += 1
        assert candidate.locator.char_start == expected_start
        assert candidate.locator.char_end == expected_end
        assert text[candidate.locator.char_start : candidate.locator.char_end] == excerpt
    assert old_mismatch == 15
