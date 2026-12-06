"""Three-material E2E session orchestration (test side only).

One process, one ``BudgetState``, explicit job ids. Each job is preflighted
against the production claim order before the worker is allowed to claim it,
so a stray queued job cannot be executed instead of the requested one.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.db.session import create_session_factory
from app.modules.agent.execution import ExecutionStatus
from app.modules.agent.gateway import AgentGateway
from app.worker_main import register_extract_material_handler, run_extract_iteration
from tests.e2e.harness import (
    BudgetState,
    E2EConfig,
    E2EConfigError,
    RecordingGateway,
    assert_claim_target,
    assert_isolated_job_set,
    e2e_settings,
    prepare_single_attempt_job,
    write_evidence,
)
from tests.e2e.provider_capture import ProviderCapture

_FOUR_DECIMALS = Decimal("0.0001")
_WHITESPACE = re.compile(r"\s+")
_FORMAL_ITEM_CODES = frozenset(
    {"rent_monthly", "deposit_amount", "payment_terms"}
)


def _canonical_evidence(text: str) -> str:
    """Ignore whitespace only; keep every non-whitespace character in order."""

    return _WHITESPACE.sub("", text)


def _decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


@dataclass(frozen=True)
class JobVerdict:
    """Final per-Job decision used by the session runner.

    ``ok`` is true only when the execution status, dropped count, Job row,
    call count, expected candidate set and persisted business rows all agree.
    """

    ok: bool
    errors: tuple[str, ...]
    expected_count: int
    persisted_count: int
    dropped: int | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "errors": list(self.errors),
            "expected_count": self.expected_count,
            "persisted_count": self.persisted_count,
            "dropped": self.dropped,
        }


def _compare_fields(
    material_key: str,
    code: str,
    expected_spec: Mapping[str, Any],
    persisted: Mapping[str, Any],
    errors: list[str],
) -> None:
    """Compare one matched candidate's stable business fields."""

    has_number = expected_spec.get("number") is not None
    has_text = expected_spec.get("text") is not None
    if has_number == has_text:
        errors.append(
            f"{material_key}/{code}: expected spec must contain exactly one of number/text"
        )
        return

    if has_number:
        expected_number = _decimal(expected_spec.get("number"))
        actual_number = _decimal(persisted.get("value_num"))
        if expected_number is None or actual_number is None:
            errors.append(
                f"{material_key}/{code}: value_num missing or invalid "
                f"(expected={expected_spec.get('number')!r}, actual={persisted.get('value_num')!r})"
            )
        elif expected_number.quantize(_FOUR_DECIMALS) != actual_number.quantize(
            _FOUR_DECIMALS
        ):
            errors.append(
                f"{material_key}/{code}: value_num mismatch "
                f"(expected={expected_number}, actual={actual_number})"
            )
    else:
        expected_text = str(expected_spec.get("text") or "").strip()
        actual_text = persisted.get("value_text")
        if not isinstance(actual_text, str) or actual_text.strip() != expected_text:
            errors.append(
                f"{material_key}/{code}: value_text mismatch "
                f"(expected={expected_text!r}, actual={actual_text!r})"
            )
        if persisted.get("value_num") is not None:
            errors.append(
                f"{material_key}/{code}: expected text value but persisted value_num="
                f"{persisted.get('value_num')!r}"
            )

    expected_unit = expected_spec.get("unit")
    actual_unit = persisted.get("unit")
    if expected_unit in (None, ""):
        if actual_unit not in (None, ""):
            errors.append(
                f"{material_key}/{code}: unexpected unit {actual_unit!r}"
            )
    elif actual_unit != expected_unit:
        errors.append(
            f"{material_key}/{code}: unit mismatch "
            f"(expected={expected_unit!r}, actual={actual_unit!r})"
        )

    expected_excerpt = expected_spec.get("excerpt")
    actual_excerpt = persisted.get("excerpt")
    if not isinstance(expected_excerpt, str) or not isinstance(actual_excerpt, str):
        errors.append(
            f"{material_key}/{code}: excerpt missing "
            f"(expected={expected_excerpt!r}, actual={actual_excerpt!r})"
        )
    elif _canonical_evidence(expected_excerpt) != _canonical_evidence(
        actual_excerpt
    ):
        errors.append(
            f"{material_key}/{code}: excerpt mismatch "
            f"(expected={expected_excerpt!r}, actual={actual_excerpt!r})"
        )

    expected_condition = expected_spec.get("condition_label")
    actual_condition = persisted.get("condition_label")
    expected_condition_text = (
        expected_condition.strip()
        if isinstance(expected_condition, str) and expected_condition.strip()
        else None
    )
    actual_condition_text = (
        actual_condition.strip()
        if isinstance(actual_condition, str) and actual_condition.strip()
        else None
    )
    if expected_condition_text != actual_condition_text:
        errors.append(
            f"{material_key}/{code}: condition_label mismatch "
            f"(expected={expected_condition_text!r}, actual={actual_condition_text!r})"
        )


def _expected_fact_signature(code: str, spec: Mapping[str, Any]) -> tuple[Any, ...]:
    """Stable full-fact key used only to reject duplicate expected candidates."""

    if spec.get("number") is not None:
        number = _decimal(spec.get("number"))
        value: tuple[Any, ...] = (
            ("number", number.quantize(_FOUR_DECIMALS))
            if number is not None
            else ("invalid", str(spec.get("number")))
        )
    elif spec.get("text") is not None:
        value = ("text", str(spec.get("text")).strip())
    else:
        value = ("invalid", "")
    excerpt = spec.get("excerpt")
    condition = spec.get("condition_label")
    return (
        code,
        value,
        spec.get("unit") or None,
        _canonical_evidence(excerpt) if isinstance(excerpt, str) else "",
        condition.strip()
        if isinstance(condition, str) and condition.strip()
        else None,
    )


def compare_expected_persisted(
    *,
    material_key: str,
    expected: Mapping[str, Any] | None,
    persisted: Mapping[str, Any] | None,
) -> tuple[list[str], int, int]:
    """Compare expected items with persisted assertions.

    Matching rules:
    - a candidate's ``item_code`` comes from the expected spec's explicit
      ``item_code`` (the fixture key is only a human-readable test label);
    - formal codes (rent_monthly/deposit_amount/payment_terms) must match the
      same persisted code and never fall back to ``new``;
    - non-formal items must use ``item_code="new"``; their matching key is
      the whitespace-normalized excerpt, never name similarity;
    - the same item_code may have multiple independent facts (for example two
      payment_terms candidates), matched by their distinct excerpts;
    - completely duplicate expected or persisted facts are rejected.

    Values, units, excerpts and condition_label are compared after matching.
    Generated ids, timestamps, category, nature and display names are not
    compared.
    """

    errors: list[str] = []
    if not isinstance(expected, Mapping):
        return [f"{material_key}: expected mapping is missing"], 0, 0
    expected_specs = expected.get("expected")
    if not isinstance(expected_specs, Mapping):
        return [f"{material_key}: expected.expected mapping is missing"], 0, 0
    raw_expected = [
        (str(code), spec)
        for code, spec in expected_specs.items()
        if isinstance(code, str) and not code.startswith("_")
    ]
    if not isinstance(persisted, Mapping):
        return [f"{material_key}: persisted mapping is missing"], len(raw_expected), 0
    assertions = persisted.get("assertions")
    if not isinstance(assertions, list):
        return (
            [f"{material_key}: persisted.assertions is missing or not a list"],
            len(raw_expected),
            0,
        )

    expected_items: list[tuple[str, Mapping[str, Any], str]] = []
    seen_facts: set[tuple[Any, ...]] = set()
    for code, spec in raw_expected:
        if not isinstance(spec, Mapping):
            errors.append(f"{material_key}/{code}: expected spec is not a mapping")
            continue
        declared = spec.get("item_code")
        if declared is None:
            expected_code = code
        elif isinstance(declared, str) and declared:
            expected_code = declared
        else:
            errors.append(
                f"{material_key}/{code}: expected item_code must be a non-empty string"
            )
            continue
        if expected_code not in _FORMAL_ITEM_CODES and expected_code != "new":
            errors.append(
                f"{material_key}/{code}: non-formal expected item_code must be 'new', "
                f"got {expected_code!r}"
            )
            continue
        if code in _FORMAL_ITEM_CODES and expected_code != code:
            errors.append(
                f"{material_key}/{code}: formal item_code cannot be {expected_code!r}"
            )
            continue
        signature = _expected_fact_signature(expected_code, spec)
        if signature in seen_facts:
            errors.append(f"{material_key}/{code}: duplicate expected fact")
            continue
        seen_facts.add(signature)
        expected_items.append((code, spec, expected_code))

    used: set[int] = set()
    matches: list[tuple[str, Mapping[str, Any], Mapping[str, Any]]] = []

    for code, spec, expected_code in expected_items:
        expected_excerpt = spec.get("excerpt")
        if not isinstance(expected_excerpt, str):
            errors.append(f"{material_key}/{code}: expected excerpt is missing")
            continue
        candidates = [
            index
            for index, item in enumerate(assertions)
            if index not in used
            and isinstance(item, Mapping)
            and item.get("item_code") == expected_code
        ]
        same_excerpt = [
            index
            for index in candidates
            if isinstance(assertions[index].get("excerpt"), str)
            and _canonical_evidence(assertions[index]["excerpt"])
            == _canonical_evidence(expected_excerpt)
        ]
        if len(same_excerpt) > 1:
            errors.append(
                f"{material_key}/{code}: duplicate persisted fact "
                f"(item_code={expected_code!r})"
            )
            used.update(same_excerpt)
            continue
        if len(same_excerpt) == 1:
            index = same_excerpt[0]
        else:
            expected_with_code = sum(
                1 for _label, _spec, item_code in expected_items
                if item_code == expected_code
            )
            if expected_with_code == 1 and len(candidates) == 1:
                # Pair the sole candidate for this code so value/excerpt/unit/
                # condition differences are reported as field mismatches.
                index = candidates[0]
            else:
                errors.append(
                    f"{material_key}/{code}: persisted candidate is missing "
                    f"(item_code={expected_code!r}, excerpt={expected_excerpt!r})"
                )
                continue
        used.add(index)
        matches.append((code, spec, assertions[index]))

    for index, item in enumerate(assertions):
        if index in used:
            continue
        if not isinstance(item, Mapping):
            errors.append(f"{material_key}: persisted assertion {index} is not a mapping")
            continue
        errors.append(
            f"{material_key}: unexpected persisted candidate "
            f"item_code={item.get('item_code')!r} name={item.get('name')!r}"
        )

    for code, spec, item in matches:
        _compare_fields(material_key, code, spec, item, errors)

    expected_count = len(expected_items)
    persisted_count = len(assertions)
    if expected_count != persisted_count:
        errors.append(
            f"{material_key}: candidate count mismatch "
            f"(expected={expected_count}, persisted={persisted_count})"
        )
    return errors, expected_count, persisted_count


def judge_job_result(
    *,
    material_key: str,
    expected: Mapping[str, Any] | None,
    status: ExecutionStatus,
    job: Mapping[str, Any] | None,
    persisted: Mapping[str, Any] | None,
    model_calls: int,
    job_calls: int,
) -> JobVerdict:
    """Final per-Job verdict used by ``run_session``.

    Any unclassified result, missing dropped count, non-zero dropped count,
    failed Job, extra/missing/duplicate candidate or field mismatch makes the
    verdict fail.
    """

    errors: list[str] = []
    dropped = getattr(status, "dropped", None)
    if not isinstance(dropped, int) or isinstance(dropped, bool):
        errors.append(f"{material_key}: dropped count is unavailable or invalid")
    elif dropped != 0:
        errors.append(f"{material_key}: dropped={dropped}, expected 0")

    outcome = getattr(status, "outcome", None)
    if outcome != "succeeded":
        errors.append(f"{material_key}: execution outcome is {outcome!r}, expected 'succeeded'")

    if not isinstance(job, Mapping):
        errors.append(f"{material_key}: job row is unavailable")
    else:
        if job.get("status") != "succeeded":
            errors.append(
                f"{material_key}: job status is {job.get('status')!r}, expected 'succeeded'"
            )
        if job.get("attempt") != 1:
            errors.append(
                f"{material_key}: job attempt is {job.get('attempt')!r}, expected 1"
            )
        if job.get("max_attempts") != 1:
            errors.append(
                f"{material_key}: max_attempts is {job.get('max_attempts')!r}, expected 1"
            )
        if job.get("error_code") is not None or job.get("last_error") is not None:
            errors.append(
                f"{material_key}: job has an error "
                f"(error_code={job.get('error_code')!r}, last_error={job.get('last_error')!r})"
            )

    if model_calls != 1:
        errors.append(f"{material_key}: model_calls={model_calls}, expected 1")
    if job_calls != 1:
        errors.append(f"{material_key}: job_calls={job_calls}, expected 1")

    comparison_errors, expected_count, persisted_count = compare_expected_persisted(
        material_key=material_key,
        expected=expected,
        persisted=persisted,
    )
    errors.extend(comparison_errors)
    return JobVerdict(
        ok=not errors,
        errors=tuple(errors),
        expected_count=expected_count,
        persisted_count=persisted_count,
        dropped=dropped if isinstance(dropped, int) and not isinstance(dropped, bool) else None,
    )



def _json_value(value: Any) -> Any:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def build_evidence(
    *,
    job_id: uuid.UUID,
    material_id: Any,
    expected: Mapping[str, Any] | None,
    status: ExecutionStatus,
    job: Mapping[str, Any],
    model_calls: Sequence[Mapping[str, Any]],
    raw_calls: Sequence[Mapping[str, Any]],
    persisted: Mapping[str, Any] | None,
    budget: Mapping[str, Any],
    comparison: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Correlate raw provider output, parsed output and persisted rows.

    ``dropped`` is always present, including zero, so a silent evidence-filter
    drop cannot be mistaken for a clean extraction. ``comparison`` is the
    final per-Job verdict from ``judge_job_result``.
    """

    return {
        "job_id": str(job_id),
        "material_id": None if material_id is None else str(material_id),
        "expected": dict(expected or {}),
        "outcome": status.outcome,
        "dropped": status.dropped,
        "model_calls": len(model_calls),
        "raw_provider_calls": list(raw_calls),
        "parsed_model_calls": list(model_calls),
        "persisted": dict(persisted or {}),
        "job": dict(job),
        "budget": dict(budget),
        "comparison": dict(comparison or {}),
    }


def _job_row(connection: Any, job_id: uuid.UUID) -> dict[str, Any]:
    row = (
        connection.execute(
            text(
                "SELECT status, attempt, max_attempts, error_code, last_error, "
                "model, prompt_version, tokens_in, tokens_out, latency_ms, "
                "started_at, finished_at, target_id FROM agent_jobs WHERE id = :job_id"
            ),
            {"job_id": job_id},
        )
        .mappings()
        .one()
    )
    return {key: _json_value(value) for key, value in row.items()}


def _remaining_are_queued(
    connection: Any,
    job_ids: Sequence[uuid.UUID],
    completed: int,
) -> None:
    rows = connection.execute(
        text("SELECT id, status FROM agent_jobs WHERE id = ANY(:ids)"),
        {"ids": list(job_ids)},
    ).mappings()
    statuses = {row["id"]: row["status"] for row in rows}
    for index, job_id in enumerate(job_ids):
        expected = "succeeded" if index <= completed else "queued"
        if statuses.get(job_id) != expected:
            raise E2EConfigError(
                f"unexpected job status after session step {completed + 1}: "
                f"{job_id} is {statuses.get(job_id)!r}, expected {expected!r}"
            )


def run_session(
    config: E2EConfig,
    state: BudgetState,
    completion: Any,
    job_ids: Sequence[uuid.UUID],
    evidence_dir: Path,
    *,
    worker_id: str,
    clock: Callable[[], datetime] | None = None,
    expected_by_job: Mapping[str, Mapping[str, Any]] | None = None,
    capture: ProviderCapture | None = None,
    snapshot: Callable[[uuid.UUID], dict[str, Any]] | None = None,
) -> int:
    """Run the requested material jobs sequentially under one shared budget.

    ``expected_by_job`` keys are job ids as strings. Each Job's expected items
    are compared with the persisted business rows by ``judge_job_result``; a
    missing expected mapping, non-zero dropped count, extra/missing candidate
    or any field mismatch stops the session with exit code 1.
    """

    current_time = clock or (lambda: datetime.now(timezone.utc))
    admin_engine = create_engine(config.admin_database_url, pool_pre_ping=True)
    app_engine = create_engine(config.database_url, pool_pre_ping=True)
    evidence_root = Path(evidence_dir)
    try:
        factory = create_session_factory(app_engine)
        gateway = RecordingGateway(AgentGateway(e2e_settings(config), completion))
        register_extract_material_handler(factory, gateway)

        with Session(admin_engine) as session:
            assert_isolated_job_set(session, job_ids, current_time())
            session.rollback()

        for index, job_id in enumerate(job_ids):
            now = current_time()
            with Session(admin_engine) as session:
                prepare_single_attempt_job(session, job_id)
                session.commit()
            with Session(admin_engine) as session:
                assert_claim_target(session, job_id, now)
                session.rollback()

            state.begin_job(str(job_id))
            gateway.reset()
            status = run_extract_iteration(factory, worker_id, now, clock=current_time)
            if status is None:
                print(f"session job {index + 1}/{len(job_ids)} was not claimed")
                return 1

            with app_engine.connect() as connection:
                job = _job_row(connection, job_id)
            expected = None if expected_by_job is None else expected_by_job.get(str(job_id))
            if expected is not None:
                prepared_material = expected.get("material_id")
                if prepared_material not in (None, job.get("target_id")):
                    print(
                        "claimed job target does not match the prepared material; "
                        f"job={job_id} target={job.get('target_id')} "
                        f"prepared={prepared_material}"
                    )
                    return 1
            persisted = snapshot(job_id) if snapshot is not None else {}
            raw_calls = capture.for_job(str(job_id)) if capture is not None else []
            material_key = (
                str(expected.get("key"))
                if isinstance(expected, Mapping) and expected.get("key") is not None
                else str(job_id)
            )
            verdict = judge_job_result(
                material_key=material_key,
                expected=expected,
                status=status,
                job=job,
                persisted=persisted,
                model_calls=len(gateway.calls),
                job_calls=state.job_calls,
            )
            evidence_path = write_evidence(
                evidence_root / f"{index + 1:02d}-{job_id}.json",
                build_evidence(
                    job_id=job_id,
                    material_id=job.get("target_id"),
                    expected=expected,
                    status=status,
                    job=job,
                    model_calls=gateway.calls,
                    raw_calls=raw_calls,
                    persisted=persisted,
                    budget={
                        "run_id": state.run_id,
                        "requests_used": state.requests_used,
                        "job_calls": state.job_calls,
                    },
                    comparison=verdict.as_dict(),
                ),
                secret=config.api_key,
            )
            print(
                f"session job {index + 1}/{len(job_ids)} job={job_id} "
                f"outcome={status.outcome} dropped={status.dropped} "
                f"comparison={'PASS' if verdict.ok else 'FAIL'} "
                f"raw_calls={len(raw_calls)} "
                f"tokens_in={job.get('tokens_in')} tokens_out={job.get('tokens_out')} "
                f"requests_used={state.requests_used}"
            )
            print(f"evidence: {evidence_path}")
            if not verdict.ok:
                for error in verdict.errors:
                    print(f"assertion failed: {error}")
                return 1
            with app_engine.connect() as connection:
                try:
                    _remaining_are_queued(connection, job_ids, index)
                except E2EConfigError as exc:
                    print(str(exc))
                    return 1
        return 0
    finally:
        app_engine.dispose()
        admin_engine.dispose()
