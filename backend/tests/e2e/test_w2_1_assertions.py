"""W2.1 automatic expected/persisted and dropped assertions.

These tests exercise ``judge_job_result``, the final per-Job decision used by
``run_session``. They do not open a database or call a provider.
"""

from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace
import uuid

from app.domain.constants import FORMAL_ITEM_CATALOG
from app.modules.agent.execution import ExecutionStatus
from tests.e2e.fixtures import SAMPLE_ONE, SAMPLE_THREE, SAMPLE_TWO
from tests.e2e.session import JobVerdict, judge_job_result, run_session


def _assertion(code: str, spec: dict[str, object]) -> dict[str, object]:
    if spec.get("number") is not None:
        value_num = str(
            Decimal(str(spec["number"])).quantize(Decimal("0.0001"))
        )
        value_text = None
    else:
        value_num = None
        value_text = spec.get("text")
    return {
        "item_code": spec.get("item_code", code),
        "name": spec.get("name", code),
        "value_text": value_text,
        "value_num": value_num,
        "unit": spec.get("unit"),
        "excerpt": spec["excerpt"],
        "condition_label": spec.get("condition_label"),
    }


def _expected(material) -> dict[str, object]:
    return {"key": material.key, "expected": material.expected}


def _assertions(material) -> list[dict[str, object]]:
    return [
        _assertion(code, spec)
        for code, spec in material.expected.items()
        if not code.startswith("_")
    ]


def _job(**overrides: object) -> dict[str, object]:
    job: dict[str, object] = {
        "status": "succeeded",
        "attempt": 1,
        "max_attempts": 1,
        "error_code": None,
        "last_error": None,
    }
    job.update(overrides)
    return job


def _verdict(
    material,
    assertions: list[dict[str, object]] | None = None,
    *,
    expected: dict[str, object] | None = None,
    dropped: int | None = 0,
    status: ExecutionStatus | None = None,
    job: dict[str, object] | None = None,
    model_calls: int = 1,
    job_calls: int = 1,
) -> JobVerdict:
    return judge_job_result(
        material_key=material.key,
        expected=_expected(material) if expected is None else expected,
        status=status or ExecutionStatus("succeeded", dropped=dropped),  # type: ignore[arg-type]
        job=_job() if job is None else job,
        persisted={"assertions": _assertions(material) if assertions is None else assertions},
        model_calls=model_calls,
        job_calls=job_calls,
    )


def test_expected_and_persisted_exact_match_passes() -> None:
    for material in (SAMPLE_ONE, SAMPLE_TWO):
        verdict = _verdict(material)
        assert verdict.ok is True, verdict.errors
        assert verdict.dropped == 0
        assert verdict.expected_count == len([
            code for code in material.expected if not code.startswith("_")
        ])


def test_same_item_code_multiple_distinct_facts_passes() -> None:
    labels = ("payment_terms", "payment_terms_due")
    expected = {
        "key": "medium",
        "expected": {label: SAMPLE_TWO.expected[label] for label in labels},
    }
    assertions = [
        _assertion(label, SAMPLE_TWO.expected[label]) for label in labels
    ]
    verdict = judge_job_result(
        material_key="medium",
        expected=expected,
        status=ExecutionStatus("succeeded", dropped=0),
        job=_job(),
        persisted={"assertions": assertions},
        model_calls=1,
        job_calls=1,
    )
    assert verdict.ok is True, verdict.errors
    assert verdict.expected_count == 2
    assert verdict.persisted_count == 2


def test_ambiguous_material_expects_no_candidates() -> None:
    verdict = _verdict(SAMPLE_THREE)
    assert verdict.ok is True, verdict.errors
    assert verdict.expected_count == 0
    assert verdict.persisted_count == 0


def test_expected_fixture_uses_only_frozen_formal_codes_and_new_for_nonformal() -> None:
    formal = {entry.item_code for entry in FORMAL_ITEM_CATALOG}
    assert formal == {"rent_monthly", "payment_terms", "deposit_amount"}
    assert "late_fee" not in formal
    for key, spec in SAMPLE_TWO.expected.items():
        if key.startswith("_"):
            continue
        declared = spec.get("item_code", key)
        if declared in formal:
            assert declared in formal
        else:
            assert declared == "new"
            assert isinstance(spec.get("name"), str) and spec["name"].strip()
    payment_terms = [
        spec for spec in SAMPLE_TWO.expected.values()
        if isinstance(spec, dict) and spec.get("item_code") == "payment_terms"
    ]
    assert len(payment_terms) == 2


def test_medium_expected_excerpts_are_contiguous_source_substrings() -> None:
    for key, spec in SAMPLE_TWO.expected.items():
        if key.startswith("_"):
            continue
        assert spec["excerpt"] in SAMPLE_TWO.text, key


def test_medium_expected_value_texts_are_source_faithful() -> None:
    for key in ("property_fee", "internet_fee", "utility_fee", "late_fee"):
        assert SAMPLE_TWO.expected[key]["text"] in SAMPLE_TWO.text, key
    assert SAMPLE_TWO.expected["payment_terms"]["text"] == "租金按月支付"
    assert (
        SAMPLE_TWO.expected["payment_terms_due"]["text"]
        == "承租方应于每月 5 日前支付当月租金"
    )


def test_candidate_count_mismatch_fails() -> None:
    assertions = _assertions(SAMPLE_ONE)[:-1]
    verdict = _verdict(SAMPLE_ONE, assertions)
    assert verdict.ok is False
    assert any("candidate count mismatch" in error for error in verdict.errors)


def test_missing_persisted_candidate_fails() -> None:
    assertions = _assertions(SAMPLE_TWO)
    removed = assertions.pop(0)
    verdict = _verdict(SAMPLE_TWO, assertions)
    assert verdict.ok is False
    assert any(removed["item_code"] in error and "missing" in error for error in verdict.errors)


def test_extra_persisted_candidate_fails() -> None:
    assertions = _assertions(SAMPLE_ONE)
    assertions.append(
        {
            "item_code": "unexpected",
            "name": "多余",
            "value_text": "多余",
            "value_num": None,
            "unit": None,
            "excerpt": "多余",
        }
    )
    verdict = _verdict(SAMPLE_ONE, assertions)
    assert verdict.ok is False
    assert any("unexpected persisted candidate" in error for error in verdict.errors)


def test_duplicate_persisted_candidate_fails() -> None:
    assertions = _assertions(SAMPLE_ONE)
    assertions.append(deepcopy(assertions[0]))
    verdict = _verdict(SAMPLE_ONE, assertions)
    assert verdict.ok is False
    assert any("duplicate persisted fact" in error for error in verdict.errors)


def test_duplicate_same_code_fact_fails() -> None:
    spec = SAMPLE_TWO.expected["payment_terms"]
    expected = {"key": "medium", "expected": {"payment_terms": spec}}
    assertion = _assertion("payment_terms", spec)
    verdict = judge_job_result(
        material_key="medium",
        expected=expected,
        status=ExecutionStatus("succeeded", dropped=0),
        job=_job(),
        persisted={"assertions": [assertion, deepcopy(assertion)]},
        model_calls=1,
        job_calls=1,
    )
    assert verdict.ok is False
    assert any("duplicate persisted fact" in error for error in verdict.errors)


def test_duplicate_expected_fact_fails() -> None:
    spec = SAMPLE_TWO.expected["payment_terms"]
    expected = {
        "key": "medium",
        "expected": {
            "payment_terms": spec,
            "payment_terms_copy": deepcopy(spec),
        },
    }
    verdict = judge_job_result(
        material_key="medium",
        expected=expected,
        status=ExecutionStatus("succeeded", dropped=0),
        job=_job(),
        persisted={"assertions": [_assertion("payment_terms", spec)]},
        model_calls=1,
        job_calls=1,
    )
    assert verdict.ok is False
    assert any("duplicate expected fact" in error for error in verdict.errors)


def test_key_value_mismatch_fails() -> None:
    assertions = _assertions(SAMPLE_ONE)
    target = next(item for item in assertions if item["item_code"] == "rent_monthly")
    target["value_num"] = "4501.0000"
    verdict = _verdict(SAMPLE_ONE, assertions)
    assert verdict.ok is False
    assert any("value_num mismatch" in error for error in verdict.errors)


def test_expected_number_but_persisted_text_fails() -> None:
    assertions = _assertions(SAMPLE_ONE)
    target = next(item for item in assertions if item["item_code"] == "rent_monthly")
    target["value_num"] = None
    target["value_text"] = "4500元/月"
    verdict = _verdict(SAMPLE_ONE, assertions)
    assert verdict.ok is False
    assert any("value_num missing" in error for error in verdict.errors)


def test_unit_mismatch_fails() -> None:
    assertions = _assertions(SAMPLE_ONE)
    target = next(item for item in assertions if item["item_code"] == "rent_monthly")
    target["unit"] = "元"
    verdict = _verdict(SAMPLE_ONE, assertions)
    assert verdict.ok is False
    assert any("unit mismatch" in error for error in verdict.errors)


def test_excerpt_mismatch_fails() -> None:
    assertions = _assertions(SAMPLE_ONE)
    target = next(item for item in assertions if item["item_code"] == "rent_monthly")
    target["excerpt"] = "月租金：4501 元/月。"
    verdict = _verdict(SAMPLE_ONE, assertions)
    assert verdict.ok is False
    assert any("excerpt mismatch" in error for error in verdict.errors)


def test_dropped_zero_passes() -> None:
    verdict = _verdict(SAMPLE_ONE, dropped=0)
    assert verdict.ok is True, verdict.errors


def test_dropped_positive_fails() -> None:
    verdict = _verdict(SAMPLE_ONE, dropped=1)
    assert verdict.ok is False
    assert any("dropped=1" in error for error in verdict.errors)


def test_dropped_unavailable_fails() -> None:
    verdict = judge_job_result(
        material_key="simple",
        expected=_expected(SAMPLE_ONE),
        status=ExecutionStatus("succeeded", dropped=None),  # type: ignore[arg-type]
        job=_job(),
        persisted={"assertions": _assertions(SAMPLE_ONE)},
        model_calls=1,
        job_calls=1,
    )
    assert verdict.ok is False
    assert any("dropped count is unavailable" in error for error in verdict.errors)


def test_job_execution_failure_fails() -> None:
    verdict = judge_job_result(
        material_key="simple",
        expected=_expected(SAMPLE_ONE),
        status=ExecutionStatus("failed", dropped=0),
        job=_job(status="failed", error_code="schema", last_error="schema"),
        persisted={"assertions": _assertions(SAMPLE_ONE)},
        model_calls=1,
        job_calls=1,
    )
    assert verdict.ok is False
    assert any("execution outcome" in error for error in verdict.errors)
    assert any("job status" in error for error in verdict.errors)


def test_unexpected_model_call_count_fails() -> None:
    verdict = _verdict(SAMPLE_ONE, model_calls=2, job_calls=2)
    assert verdict.ok is False
    assert any("model_calls=2" in error for error in verdict.errors)
    assert any("job_calls=2" in error for error in verdict.errors)


def test_late_fee_condition_label_must_match() -> None:
    spec = SAMPLE_TWO.expected["late_fee"]
    expected = {"key": "medium", "expected": {"late_fee": spec}}
    assertion = _assertion("new", spec)
    verdict = judge_job_result(
        material_key="medium",
        expected=expected,
        status=ExecutionStatus("succeeded", dropped=0),
        job=_job(),
        persisted={"assertions": [assertion]},
        model_calls=1,
        job_calls=1,
    )
    assert verdict.ok is True, verdict.errors

    assertion["condition_label"] = "错误条件"
    verdict = judge_job_result(
        material_key="medium",
        expected=expected,
        status=ExecutionStatus("succeeded", dropped=0),
        job=_job(),
        persisted={"assertions": [assertion]},
        model_calls=1,
        job_calls=1,
    )
    assert verdict.ok is False
    assert any("condition_label mismatch" in error for error in verdict.errors)


def test_non_formal_expected_item_may_match_new_code_by_name_and_excerpt() -> None:
    spec = SAMPLE_TWO.expected["property_fee"]
    expected = {
        "key": "medium",
        "expected": {"property_fee": spec},
    }
    assertion = _assertion("new", spec)
    verdict = judge_job_result(
        material_key="medium",
        expected=expected,
        status=ExecutionStatus("succeeded", dropped=0),
        job=_job(),
        persisted={"assertions": [assertion]},
        model_calls=1,
        job_calls=1,
    )
    assert verdict.ok is True, verdict.errors


def test_formal_expected_item_does_not_fall_back_to_new() -> None:
    spec = SAMPLE_ONE.expected["rent_monthly"]
    expected = {
        "key": "simple",
        "expected": {"rent_monthly": spec},
    }
    assertion = _assertion("new", spec)
    verdict = judge_job_result(
        material_key="simple",
        expected=expected,
        status=ExecutionStatus("succeeded", dropped=0),
        job=_job(),
        persisted={"assertions": [assertion]},
        model_calls=1,
        job_calls=1,
    )
    assert verdict.ok is False
    assert any("rent_monthly" in error and "missing" in error for error in verdict.errors)


def test_non_formal_new_match_requires_exact_excerpt() -> None:
    spec = SAMPLE_TWO.expected["property_fee"]
    expected = {"key": "medium", "expected": {"property_fee": spec}}
    assertion = _assertion("new", spec)
    assertion["excerpt"] = assertion["excerpt"] + "额外尾句"
    verdict = judge_job_result(
        material_key="medium",
        expected=expected,
        status=ExecutionStatus("succeeded", dropped=0),
        job=_job(),
        persisted={"assertions": [assertion]},
        model_calls=1,
        job_calls=1,
    )
    assert verdict.ok is False
    assert any(
        "property_fee" in error
        and ("missing" in error or "excerpt mismatch" in error)
        for error in verdict.errors
    )


def test_persisted_assertions_missing_fails() -> None:
    verdict = judge_job_result(
        material_key="simple",
        expected=_expected(SAMPLE_ONE),
        status=ExecutionStatus("succeeded", dropped=0),
        job=_job(),
        persisted={},
        model_calls=1,
        job_calls=1,
    )
    assert verdict.ok is False
    assert any("persisted.assertions" in error for error in verdict.errors)


def test_expected_mapping_missing_fails() -> None:
    verdict = judge_job_result(
        material_key="simple",
        expected=None,
        status=ExecutionStatus("succeeded", dropped=0),
        job=_job(),
        persisted={"assertions": []},
        model_calls=1,
        job_calls=1,
    )
    assert verdict.ok is False
    assert any("expected mapping is missing" in error for error in verdict.errors)


# --- final session decision path (no DB, no provider) ---------------------


class _Context:
    def __init__(self, *args: object, **kwargs: object) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args: object) -> bool:
        return False

    def rollback(self) -> None:
        pass

    def commit(self) -> None:
        pass


class _Engine:
    def connect(self) -> _Context:
        return _Context()

    def dispose(self) -> None:
        pass


class _Gateway:
    def __init__(self, *args: object, **kwargs: object) -> None:
        self.calls = [object()]

    def reset(self) -> None:
        pass


class _State:
    requests_used = 1
    job_calls = 1
    run_id = "w2.1-test"

    def begin_job(self, job_id: str) -> None:
        pass


def _run_session_decision(monkeypatch, tmp_path, *, status, job, persisted) -> int:
    import tests.e2e.session as session_module

    job_id = uuid.uuid4()
    expected = _expected(SAMPLE_ONE)

    monkeypatch.setattr(session_module, "create_engine", lambda *a, **k: _Engine())
    monkeypatch.setattr(session_module, "create_session_factory", lambda *a, **k: object())
    monkeypatch.setattr(session_module, "Session", _Context)
    monkeypatch.setattr(session_module, "AgentGateway", lambda *a, **k: object())
    monkeypatch.setattr(session_module, "e2e_settings", lambda *a, **k: object())
    monkeypatch.setattr(session_module, "RecordingGateway", _Gateway)
    monkeypatch.setattr(session_module, "register_extract_material_handler", lambda *a, **k: None)
    monkeypatch.setattr(session_module, "run_extract_iteration", lambda *a, **k: status)
    monkeypatch.setattr(session_module, "assert_isolated_job_set", lambda *a, **k: None)
    monkeypatch.setattr(session_module, "prepare_single_attempt_job", lambda *a, **k: None)
    monkeypatch.setattr(session_module, "assert_claim_target", lambda *a, **k: None)
    monkeypatch.setattr(session_module, "_job_row", lambda *a, **k: job)
    monkeypatch.setattr(session_module, "_remaining_are_queued", lambda *a, **k: None)
    monkeypatch.setattr(
        session_module,
        "write_evidence",
        lambda path, payload, secret=None: path,
    )

    config = SimpleNamespace(
        admin_database_url="postgresql+psycopg://admin@example/e2e",
        database_url="postgresql+psycopg://app@example/e2e",
        api_key="test-placeholder",
    )
    return run_session(
        config,  # type: ignore[arg-type]
        _State(),  # type: ignore[arg-type]
        object(),
        [job_id],
        tmp_path,
        worker_id="w2.1-worker",
        expected_by_job={str(job_id): expected},
        snapshot=lambda _job_id: persisted,
    )


def test_run_session_returns_success_when_all_assertions_pass(
    monkeypatch, tmp_path
) -> None:
    result = _run_session_decision(
        monkeypatch,
        tmp_path,
        status=ExecutionStatus("succeeded", dropped=0),
        job=_job(),
        persisted={"assertions": _assertions(SAMPLE_ONE)},
    )
    assert result == 0


def test_run_session_returns_failure_when_expected_does_not_match(
    monkeypatch, tmp_path
) -> None:
    assertions = _assertions(SAMPLE_ONE)
    assertions[0]["value_num"] = "9999.0000"
    result = _run_session_decision(
        monkeypatch,
        tmp_path,
        status=ExecutionStatus("succeeded", dropped=0),
        job=_job(),
        persisted={"assertions": assertions},
    )
    assert result == 1


def test_run_session_returns_failure_when_dropped_is_positive(
    monkeypatch, tmp_path
) -> None:
    result = _run_session_decision(
        monkeypatch,
        tmp_path,
        status=ExecutionStatus("succeeded", dropped=1),
        job=_job(),
        persisted={"assertions": _assertions(SAMPLE_ONE)},
    )
    assert result == 1


def test_run_session_returns_failure_when_job_failed(monkeypatch, tmp_path) -> None:
    result = _run_session_decision(
        monkeypatch,
        tmp_path,
        status=ExecutionStatus("failed", dropped=0),
        job=_job(status="failed", error_code="schema", last_error="schema"),
        persisted={"assertions": []},
    )
    assert result == 1
