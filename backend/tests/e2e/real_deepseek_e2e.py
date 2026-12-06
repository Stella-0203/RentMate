"""Manual, gated real-DeepSeek entry for the W2 material E2E session.

This module is intentionally not named ``test_*.py``: the normal pytest suite
must never collect or execute it. Two explicit entry points exist:

* ``--use-local-llm-key`` allows this process to read the project ``.env``
  ``LLM_API_KEY`` once, in memory, for this authorized test only. Nothing is
  written back and the key is never printed.
* ``--dry-run`` runs the same three-material session against the isolated
  database with a local fake provider. It makes no HTTP request and needs no
  key; it proves the plumbing, budget sharing and evidence correlation.

Real calls remain gated by ``RENTMATE_E2E_ENABLED=1`` and an isolated
``rentmate_llm_e2e`` database at the current Alembic head.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.db.session import create_session_factory
from app.modules.agent.gateway import AgentGateway
from app.modules.agent.llm import AgentContext
from app.modules.agent.prompting import compose_context_text
from app.worker_main import register_extract_material_handler, run_extract_iteration
from tests.e2e.budget import FileBudgetLedger
from tests.e2e.fixtures import (
    MATERIALS,
    MaterialWorld,
    business_row_counts,
    cleanup_materials,
    create_materials,
    snapshot_world,
)
from tests.e2e.harness import (
    DEV_KEY_REUSE_FLAG,
    BudgetState,
    E2EConfig,
    E2EConfigError,
    build_completion,
    e2e_settings,
    load_e2e_config,
    load_e2e_config_reusing_dev_key,
    prepare_single_attempt_job,
    verify_database_target,
    write_evidence,
)
from tests.e2e.provider_capture import (
    CapturingClient,
    ProviderCapture,
    build_capturing_openai_client,
)
from tests.e2e.session import run_session

_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_EVIDENCE_DIR = _REPO_ROOT / "_review" / "w2_e2e_evidence"

_SYNTHETIC_CALLER_TEXT = (
    "材料全文\n"
    "月租金 4500 元/月，押一付三，可入住时间为 2027-01-01。\n"
    "来源定位\n"
    "material_type=text\n"
    "title=w2-e2e-synthetic\n"
    "mime_type=text/plain\n"
    "origin=upload\n"
    "truncated=false\n"
    "total_characters=40\n"
    "provided_characters=40\n"
    "信息项目录\n"
    "item_code=rent_monthly name=月租金 category=cost nature=fact value_type=number\n"
    "房源已有值"
)

_ITEM_NAMES = {
    "rent_monthly": "月租金",
    "deposit_amount": "押金",
    "payment_terms": "付款方式",
    "property_fee": "物业费",
    "internet_fee": "网络及有线电视费",
    "utility_fee": "水、电、燃气费",
    "late_fee": "逾期违约金",
}


def _dry_run_candidates(material_key: str) -> list[dict[str, Any]]:
    """Deterministic stand-in output for the plumbing dry-run (no provider)."""

    material = next(item for item in MATERIALS if item.key == material_key)
    if material.key == "ambiguous":
        return []
    candidates: list[dict[str, Any]] = []
    for code, spec in material.expected.items():
        if code.startswith("_"):
            continue
        value = {
            "text": spec.get("text"),
            "number": spec.get("number"),
            "unit": spec.get("unit"),
        }
        candidates.append(
            {
                "target_item_code": spec.get("item_code", code),
                "name": spec.get("name", _ITEM_NAMES.get(code, code)),
                "category": "cost",
                "nature": "fact",
                "value": value,
                "excerpt": spec["excerpt"],
                "locator": {"page": None, "char_start": None, "char_end": None},
                "relation_to_existing": "new",
                "confidence": 0.9,
                "uncertainty_note": "",
                "condition_label": spec.get("condition_label"),
            }
        )
    return candidates


def _dry_response(material_key: str, index: int) -> Any:
    payload = {"candidates": _dry_run_candidates(material_key)}
    return SimpleNamespace(
        id=f"dry-run-{index}",
        model="deepseek-flash",
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=json.dumps(payload, ensure_ascii=False)
                ),
                finish_reason="stop",
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=120,
            completion_tokens=80,
            total_tokens=200,
        ),
    )


class _DryRunCompletions:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = responses
        self.calls = 0

    def create(self, **kwargs: Any) -> Any:
        if not self._responses:
            raise AssertionError("dry-run response queue exhausted")
        self.calls += 1
        return self._responses.pop(0)


class _DryRunClient:
    """OpenAI-shaped fake client used only by ``--dry-run``."""

    def __init__(self, responses: list[Any]) -> None:
        self.chat = SimpleNamespace(completions=_DryRunCompletions(responses))


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="W2 isolated material extraction E2E entry"
    )
    parser.add_argument(
        "--use-local-llm-key",
        action="store_true",
        help="read LLM_API_KEY from the project .env for this process only",
    )
    parser.add_argument(
        "--session",
        action="store_true",
        help="run the three synthetic materials in one shared-budget session",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="run the same session with a local fake provider (no HTTP, no key)",
    )
    parser.add_argument(
        "--evidence-dir",
        default=str(_DEFAULT_EVIDENCE_DIR),
        help="absolute directory for per-job evidence JSON",
    )
    parser.add_argument(
        "--ledger",
        default=None,
        help="optional absolute JSON budget ledger path",
    )
    parser.add_argument(
        "--run-id",
        default=None,
        help="ledger run id; required when --ledger is used",
    )
    args = parser.parse_args(argv)
    if args.dry_run and args.use_local_llm_key:
        parser.error("--dry-run does not read any key; do not combine with --use-local-llm-key")
    if args.ledger and not args.run_id:
        parser.error("--ledger requires --run-id")
    return args


def resolve_config(
    env: dict[str, str] | os._Environ[str],
    *,
    use_local_key: bool,
    dry_run: bool,
) -> E2EConfig:
    """Choose the key source explicitly; never fall back from the isolated key."""

    if dry_run:
        merged = dict(env)
        merged["RENTMATE_E2E_API_KEY"] = "dry-run-no-provider-call"
        return load_e2e_config(merged)
    if use_local_key:
        merged = dict(env)
        merged[DEV_KEY_REUSE_FLAG] = "1"
        return load_e2e_config_reusing_dev_key(merged)
    return load_e2e_config(env)


def _material_session(
    config: E2EConfig,
    *,
    dry_run: bool,
    evidence_dir: Path,
    ledger_path: str | None,
    run_id: str | None,
) -> int:
    engine = create_engine(
        config.database_url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5},
    )
    admin_engine = create_engine(
        config.admin_database_url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5},
    )
    factory = create_session_factory(engine)
    # Fixtures and cleanup use the migration role: rentmate_app intentionally
    # has no DELETE grant on business tables. The worker itself still runs on
    # the least-privilege application connection.
    admin_factory = create_session_factory(admin_engine)
    capture = ProviderCapture()
    worlds: list[MaterialWorld] = []
    session_result = 1
    cleanup_error: str | None = None
    try:
        worlds = create_materials(
            admin_factory,
            MATERIALS,
            prefix=f"w2e2e-{uuid.uuid4().hex[:8]}",
        )
        world_by_job = {str(world.job_id): world for world in worlds}
        expected_by_job = {
            str(world.job_id): {
                "key": world.key,
                "material_id": str(world.material_id),
                "goal": next(item.goal for item in MATERIALS if item.key == world.key),
                "expected": next(item.expected for item in MATERIALS if item.key == world.key),
            }
            for world in worlds
        }
        responses: list[Any] = []
        if dry_run:
            responses = [
                _dry_response(world.key, index + 1) for index, world in enumerate(worlds)
            ]

        state = BudgetState(
            max_requests=config.max_requests,
            max_input_tokens=config.max_input_tokens,
            max_output_tokens=config.max_output_tokens,
            ledger=FileBudgetLedger(ledger_path) if ledger_path else None,
            run_id=run_id,
        )
        if dry_run:
            inner: Any = CapturingClient(_DryRunClient(responses), capture, state)
        else:
            inner = build_capturing_openai_client(config, capture, state)
        completion = build_completion(config, state, inner_client=inner)

        session_result = run_session(
            config,
            state,
            completion,
            [world.job_id for world in worlds],
            evidence_dir,
            worker_id=f"w2-e2e-{os.getpid()}",
            expected_by_job=expected_by_job,
            capture=capture,
            snapshot=lambda job_id: snapshot_world(engine, world_by_job[str(job_id)]),
        )
    except E2EConfigError as exc:
        print(f"session refused: {exc}")
        session_result = 2
    finally:
        try:
            cleanup_materials(admin_factory, worlds)
        except Exception as exc:  # noqa: BLE001 - reported, never widened
            cleanup_error = f"{type(exc).__name__}: {exc}"
        try:
            counts = business_row_counts(admin_engine)
        except Exception as exc:  # noqa: BLE001
            counts = {}
            cleanup_error = cleanup_error or f"row-count failed: {type(exc).__name__}"
        write_evidence(
            evidence_dir / "00-session-summary.json",
            {
                "dry_run": dry_run,
                "key_source": "dry_run_placeholder" if dry_run else config.key_source,
                "database": config.database_name,
                "jobs": [
                    {"key": world.key, "job_id": str(world.job_id), "material_id": str(world.material_id)}
                    for world in worlds
                ],
                "provider_capture": capture.summary(),
                "session_result": session_result,
                "cleanup_error": cleanup_error,
                "business_row_counts": counts,
                "nonempty_business_tables": {
                    name: value for name, value in counts.items() if value
                },
            },
            secret=config.api_key,
        )
        engine.dispose()
        admin_engine.dispose()

    if cleanup_error:
        print(f"cleanup incomplete: {cleanup_error}")
        return 1
    if any(counts.values()):
        print("residual business rows remain; refusing to report success")
        return 1
    return session_result


def _run_job(config: E2EConfig, state: BudgetState, job_id: str, completion: Any) -> int:
    """Run one pre-created synthetic Job with max_attempts=1."""

    admin_engine = create_engine(config.admin_database_url, pool_pre_ping=True)
    app_engine = create_engine(config.database_url, pool_pre_ping=True)
    try:
        with Session(admin_engine) as session:
            prepare_single_attempt_job(session, job_id)
            session.commit()
        with app_engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT status, attempt, max_attempts FROM agent_jobs "
                    "WHERE id = :job_id"
                ),
                {"job_id": job_id},
            ).mappings().one()
        if row["status"] != "queued" or row["max_attempts"] != 1:
            print("E2E job preflight failed; refusing to call the provider")
            return 1

        gateway = AgentGateway(e2e_settings(config), completion)
        factory = create_session_factory(app_engine)
        register_extract_material_handler(factory, gateway)
        state.begin_job(job_id)
        run_extract_iteration(
            factory,
            "w2-e2e-worker",
            datetime.now(timezone.utc),
        )
        with app_engine.connect() as connection:
            final = connection.execute(
                text(
                    "SELECT status, attempt, max_attempts, model, prompt_version, "
                    "tokens_in, tokens_out, latency_ms FROM agent_jobs WHERE id = :job_id"
                ),
                {"job_id": job_id},
            ).mappings().one()
    finally:
        app_engine.dispose()
        admin_engine.dispose()

    print(
        "job result: "
        f"status={final['status']} attempt={final['attempt']} "
        f"max_attempts={final['max_attempts']} model={final['model']} "
        f"prompt_version={final['prompt_version']} "
        f"tokens_in={final['tokens_in']} tokens_out={final['tokens_out']} "
        f"latency_ms={final['latency_ms']} requests_used={state.requests_used}"
    )
    if final["status"] != "succeeded" or final["max_attempts"] != 1:
        return 1
    if state.requests_used < 1 or state.requests_used > config.max_requests:
        print("unexpected request count; refusing to continue")
        return 1
    return 0


def run(
    env: dict[str, str] | os._Environ[str] | None = None,
    argv: list[str] | None = None,
) -> int:
    source = os.environ if env is None else env
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if source.get("RENTMATE_E2E_ENABLED", "").strip() != "1":
        print("real E2E disabled; set RENTMATE_E2E_ENABLED=1 only with owner authorization")
        return 2

    config = resolve_config(
        source,
        use_local_key=args.use_local_llm_key,
        dry_run=args.dry_run,
    )
    identity = verify_database_target(config)
    print(
        "isolated E2E target verified: "
        f"database={identity['database']} role={identity['app_role']} "
        f"revision={identity['revision']} "
        f"key_source={'dry_run_placeholder' if args.dry_run else config.key_source} "
        f"key_present={not args.dry_run} "
        f"dry_run={args.dry_run}"
    )

    evidence_dir = Path(args.evidence_dir).resolve()
    evidence_dir.mkdir(parents=True, exist_ok=True)
    if args.dry_run or args.session:
        return _material_session(
            config,
            dry_run=args.dry_run,
            evidence_dir=evidence_dir,
            ledger_path=args.ledger,
            run_id=args.run_id,
        )

    state = BudgetState(
        max_requests=config.max_requests,
        max_input_tokens=config.max_input_tokens,
        max_output_tokens=config.max_output_tokens,
        ledger=FileBudgetLedger(args.ledger) if args.ledger else None,
        run_id=args.run_id,
    )
    capture = ProviderCapture()
    inner = build_capturing_openai_client(config, capture, state)
    completion = build_completion(config, state, inner_client=inner)
    job_id = source.get("RENTMATE_E2E_JOB_ID", "").strip()
    if job_id:
        return _run_job(config, state, job_id, completion)

    gateway = AgentGateway(e2e_settings(config), completion)
    job_id = f"w2-e2e-smoke-{uuid.uuid4()}"
    state.begin_job(job_id)
    context = AgentContext(
        task_type="extract_material",
        text=compose_context_text("extract_material", _SYNTHETIC_CALLER_TEXT),
    )

    result = gateway.execute(context)
    print(
        "result: "
        f"ok={result.ok} failure={result.failure} retryable={result.retryable} "
        f"model={result.model} prompt_version={result.prompt_version} "
        f"tokens_in={result.tokens_in} tokens_out={result.tokens_out} "
        f"latency_ms={result.latency_ms} requests_used={state.requests_used}"
    )
    if not result.ok:
        return 1
    if state.requests_used != 1:
        print("unexpected request count; refusing to continue")
        return 1
    return 0


def main() -> None:
    raise SystemExit(run())


if __name__ == "__main__":
    main()
