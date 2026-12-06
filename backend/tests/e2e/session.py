"""Three-material E2E session orchestration (test side only).

One process, one ``BudgetState``, explicit job ids. Each job is preflighted
against the production claim order before the worker is allowed to claim it,
so a stray queued job cannot be executed instead of the requested one.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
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
) -> dict[str, Any]:
    """Correlate raw provider output, parsed output and persisted rows.

    ``dropped`` is always present, including zero, so a silent evidence-filter
    drop cannot be mistaken for a clean extraction.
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
    }


def _job_row(connection: Any, job_id: uuid.UUID) -> dict[str, Any]:
    row = (
        connection.execute(
            text(
                "SELECT status, attempt, max_attempts, error_code, model, "
                "prompt_version, tokens_in, tokens_out, latency_ms, "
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

    ``expected_by_job`` keys are job ids as strings. When supplied, the job's
    persisted target must match the prepared material, so a wrong claim stops
    the session even though the preflight already proved the queue is isolated.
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
                ),
                secret=config.api_key,
            )
            print(
                f"session job {index + 1}/{len(job_ids)} job={job_id} "
                f"outcome={status.outcome} dropped={status.dropped} "
                f"raw_calls={len(raw_calls)} "
                f"tokens_in={job.get('tokens_in')} tokens_out={job.get('tokens_out')} "
                f"requests_used={state.requests_used}"
            )
            print(f"evidence: {evidence_path}")

            if status.outcome != "succeeded":
                return 1
            if len(gateway.calls) != 1 or state.job_calls != 1:
                print("expected exactly one model call for this job; stopping")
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
