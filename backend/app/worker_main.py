"""Worker process entry: ``python -m app.worker_main``.

The process reaps expired leases and runs handlers for registered task types.
Importing this module does not register a handler. ``main`` registers the
cleanup handler before the first claim.
"""

import argparse
import asyncio
import logging
import signal
import sys
import threading
from uuid import UUID, uuid4
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from importlib.util import find_spec
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.core.logging import configure_logging
from app.core.settings import Settings, get_settings, load_settings_from_file
from app.db.session import create_db_engine, create_session_factory, database_url_or_raise, public_database_target
from app.modules.agent.budget import PostgresJobCallBudget
from app.modules.agent.cleanup import CleanupTargetInvalid, make_cleanup_handler
from app.modules.agent.commitments import (
    CommunicationSource,
    M06CommunicationSource,
    make_extract_commitments_handler,
    save_commitment_result,
)
from app.modules.agent.contract import (
    ContractCallback,
    ContractSource,
    bind_contract_callback,
    make_extract_contract_items_handler,
)
from app.modules.agent.deepseek import DeepSeekCompletion
from app.modules.agent.execution import (
    ExecutionStatus,
    PreflightCheck,
    ResultCallback,
    TerminalFailureCallback,
    execute_claimed,
)
from app.modules.agent.extract import (
    make_extract_material_handler,
    mark_terminal_extraction_failure,
    persist_extracted_candidates,
)
from app.modules.agent.managed_runtime import (
    HeartbeatThread,
    ManagedAIState,
    load_managed_state,
    make_managed_preflight,
    register_managed_model_handlers,
    runtime_signature,
)
from app.modules.agent.organize import OrganizeCallback, bind_organize_callback, make_organize_observation_handler
from app.modules.agent.prompting import PROMPT_VERSION
from app.modules.agent.gateway import AgentGateway
from app.modules.extraction.service import persist_from_job
from app.modules.agent.jobs import (
    ClaimedJob,
    claim,
    complete,
    fail,
    get_handler,
    load_job_payload,
    reap_expired,
    register_handler,
    registered_task_types,
    utc_now,
)
from app.modules.verification.agent_callback import persist_contract_items
from app.modules.verification.agent_source import M08ContractSource
from app.ports.storage import LocalStorage

logger = logging.getLogger("rentmate.worker")
_POLL_SECONDS = 1
_HANDLER_ERROR = "handler_error"
_CLEANUP_TASK = "cleanup_material_file"
_CLEANUP_TARGET_ERROR = "cleanup_target_invalid"
_SUPPORTED_LLM_PROVIDERS = frozenset({"deepseek"})


def worker_database_url(settings: Settings) -> str:
    """Application database only. Migrations keep DATABASE_URL_MIGRATOR."""
    return database_url_or_raise(settings.database_url)


def describe_worker(settings: Settings) -> str:
    absolute = settings.session_absolute_ttl_seconds
    idle = settings.session_idle_ttl_seconds
    absolute_text = "unset" if absolute is None else str(absolute)
    idle_text = "unset" if idle is None else str(idle)
    registered = registered_task_types()
    handlers = (
        "no job handlers registered"
        if not registered
        else "job handlers registered: " + ",".join(registered)
    )
    extract_registered = "extract_material" in registered
    return (
        f"idle: {handlers}; "
        f"extract_material_registered={str(extract_registered).lower()}; "
        f"llm_enabled={settings.llm_enabled}; "
        f"llm_provider={settings.llm_provider.strip() or '<empty>'}; "
        f"llm_api_key_present={bool(settings.llm_api_key)}; "
        f"prompt_version={PROMPT_VERSION}; "
        f"llm_max_calls_per_job={settings.llm_max_calls_per_job}; "
        f"session_absolute_ttl_seconds={absolute_text}; "
        f"session_idle_ttl_seconds={idle_text}"
    )


def _cleanup_target_is_tombstoned(
    factory: sessionmaker[Session],
    payload: Mapping[str, Any],
) -> bool:
    """Read-only recheck performed immediately before a physical delete."""

    raw = payload.get("material_id")
    if not isinstance(raw, str) or not raw.strip():
        return False
    try:
        material_id = UUID(raw)
    except ValueError:
        return False
    session = factory()
    try:
        row = session.execute(
            text("SELECT deleted_at FROM materials WHERE id = :id"),
            {"id": material_id},
        ).first()
        return row is not None and row[0] is not None
    finally:
        session.close()


def register_worker_handlers(
    settings: Settings,
    factory: sessionmaker[Session] | None = None,
) -> None:
    """Register the cleanup handler. Call this before the poll loop, not at import.

    Production passes the session factory so every cleanup rechecks the
    material tombstone before deleting; tests that only exercise the storage
    adapter may omit it.
    """

    storage = LocalStorage(settings.storage_path)
    verifier = None
    if factory is not None:
        verifier = lambda payload: _cleanup_target_is_tombstoned(factory, payload)
    register_handler(
        _CLEANUP_TASK,
        make_cleanup_handler(storage, verifier=verifier),
    )


def register_extract_material_handler(
    factory: sessionmaker[Session],
    gateway: AgentGateway,
) -> None:
    """Register extract_material. The gateway owns the model; this does not open one."""

    register_handler("extract_material", make_extract_material_handler(factory, gateway))


def build_model_completion(settings: Settings) -> DeepSeekCompletion | None:
    """Build the configured model adapter, or None when extraction is disabled.

    A worker started with LLM_ENABLED=true must not silently run without the
    extraction handler. Missing or unsupported provider/key/model is a startup
    configuration error.
    """

    if not settings.llm_enabled:
        return None
    provider = settings.llm_provider.strip().lower()
    missing = []
    if not provider:
        missing.append("LLM_PROVIDER")
    if not settings.llm_api_key.strip():
        missing.append("LLM_API_KEY")
    if not settings.llm_model.strip():
        missing.append("LLM_MODEL")
    if missing:
        raise RuntimeError(
            "LLM_ENABLED=true but required configuration is missing: "
            + ", ".join(missing)
        )
    if provider not in _SUPPORTED_LLM_PROVIDERS:
        raise RuntimeError(
            "LLM_ENABLED=true but LLM_PROVIDER is not supported by the "
            f"current adapter: {provider!r}"
        )
    return DeepSeekCompletion(settings)


def register_agent_handlers(
    factory: sessionmaker[Session],
    settings: Settings,
    model: DeepSeekCompletion | None,
) -> bool:
    """Register extraction when a model is configured. Cleanup is registered separately."""

    if model is None:
        logger.info("agent handlers disabled because LLM_ENABLED=false")
        return False
    budget_factory = None
    if factory is not None:
        budget_factory = lambda job: PostgresJobCallBudget(
            factory,
            job,
            settings.llm_max_calls_per_job,
        )
    gateway = AgentGateway(settings, model, budget_factory=budget_factory)
    register_extract_material_handler(factory, gateway)
    register_extract_commitments_handler(M06CommunicationSource(factory), gateway)
    register_organize_observation_handler(factory, gateway)
    register_extract_contract_items_handler(M08ContractSource(factory), gateway)
    logger.info(
        "agent handlers enabled model=%s tasks=%s",
        settings.llm_model,
        ",".join(registered_task_types()),
    )
    return True


def ensure_extract_handler(model: DeepSeekCompletion | None) -> None:
    """Fail closed when an LLM-enabled worker cannot handle extract_material.

    A worker that is configured with a model but never registers the
    ``extract_material`` handler would look healthy while leaving every
    extraction job queued. This check turns that state into a startup error.
    """

    if model is None:
        return
    if "extract_material" not in registered_task_types():
        raise RuntimeError(
            "LLM_ENABLED=true but the extract_material handler is not registered"
        )


def register_extract_contract_items_handler(source: ContractSource, gateway: AgentGateway) -> None:
    """Register extract_contract_items. The source and model are injected."""

    register_handler("extract_contract_items", make_extract_contract_items_handler(source, gateway))


def register_extract_commitments_handler(source: CommunicationSource, gateway: AgentGateway) -> None:
    """Register extract_commitments. The source and model are injected."""

    register_handler("extract_commitments", make_extract_commitments_handler(source, gateway))


def register_organize_observation_handler(
    factory: sessionmaker[Session],
    gateway: AgentGateway,
) -> None:
    """Register organize_observation. The gateway owns the model; this does not open one."""

    register_handler("organize_observation", make_organize_observation_handler(factory, gateway))


def run_agent_iteration(
    factory: sessionmaker[Session],
    worker_id: str,
    now: datetime,
    *,
    source_text: str,
    callback: ResultCallback,
    clock: Callable[[], datetime] | None = None,
    on_terminal_failure: TerminalFailureCallback | None = None,
    task_types: tuple[str, ...] | None = None,
    authorized_user_id: UUID | None = None,
    authorization_generation: str | None = None,
    preflight: PreflightCheck | None = None,
) -> ExecutionStatus | None:
    """Claim one registered agent handler, then finish it through the execution fence.

    The cleanup loop stays on ``run_iteration``. This entry is for handlers that
    return ``HandlerResult``. Renewal happens only when that handler calls the
    supplied function, in its own short transaction.

    ``now`` is only the claim and reap time. After the handler returns, the
    fence uses ``clock`` or the current UTC time. It does not reuse ``now``.
    Model task types additionally require the controlled Worker's bound user
    and local config generation plus an explicit per-Job authorization.
    """

    claimed, payload, handler = _claim_work(
        factory,
        worker_id,
        now,
        task_types,
        on_terminal_failure=on_terminal_failure,
        authorized_user_id=authorized_user_id,
        authorization_generation=authorization_generation,
    )
    if claimed is None or payload is None or handler is None:
        return None
    return execute_claimed(
        factory,
        claimed,
        payload,
        handler,
        callback,
        source_text=source_text,
        clock=clock or utc_now,
        on_terminal_failure=on_terminal_failure,
        preflight=preflight,
    )


def run_extract_iteration(
    factory: sessionmaker[Session],
    worker_id: str,
    now: datetime,
    *,
    clock: Callable[[], datetime] | None = None,
    authorized_user_id: UUID | None = None,
    authorization_generation: str | None = None,
    preflight: PreflightCheck | None = None,
) -> ExecutionStatus | None:
    """Claim one extract_material job and finish it through the M04 callbacks."""

    return run_agent_iteration(
        factory,
        worker_id,
        now,
        source_text="",
        callback=persist_extracted_candidates,
        clock=clock,
        on_terminal_failure=mark_terminal_extraction_failure,
        task_types=("extract_material",),
        authorized_user_id=authorized_user_id,
        authorization_generation=authorization_generation,
        preflight=preflight,
    )


def run_organize_iteration(
    factory: sessionmaker[Session],
    worker_id: str,
    now: datetime,
    *,
    callback: OrganizeCallback,
    clock: Callable[[], datetime] | None = None,
    authorized_user_id: UUID | None = None,
    authorization_generation: str | None = None,
    preflight: PreflightCheck | None = None,
) -> ExecutionStatus | None:
    """Claim one organize_observation job and finish it through the fake callback.

    This entry is not used by the cleanup poll. It does not mark a material
    or a viewing record when the job fails.
    """

    return run_agent_iteration(
        factory,
        worker_id,
        now,
        source_text="",
        callback=bind_organize_callback(callback),
        clock=clock,
        on_terminal_failure=None,
        task_types=("organize_observation",),
        authorized_user_id=authorized_user_id,
        authorization_generation=authorization_generation,
        preflight=preflight,
    )


def run_claim_iteration(
    factory: sessionmaker[Session],
    worker_id: str,
    now: datetime,
    *,
    callback: ResultCallback,
    clock: Callable[[], datetime] | None = None,
    authorized_user_id: UUID | None = None,
    authorization_generation: str | None = None,
    preflight: PreflightCheck | None = None,
) -> ExecutionStatus | None:
    """Claim one claim-extraction job and hand its raw output to the callback.

    ``callback`` is the future M07 ``persistFromJob(db, job, output)`` boundary.
    It runs in the same transaction as ``complete``. This function does not
    write Claim rows itself and does not use ``result_json`` as persistence.
    """

    return run_agent_iteration(
        factory,
        worker_id,
        now,
        source_text="",
        callback=callback,
        clock=clock,
        on_terminal_failure=None,
        task_types=("extract_commitments", "organize_observation"),
        authorized_user_id=authorized_user_id,
        authorization_generation=authorization_generation,
        preflight=preflight,
    )


def run_contract_iteration(
    factory: sessionmaker[Session],
    worker_id: str,
    now: datetime,
    *,
    callback: ContractCallback,
    clock: Callable[[], datetime] | None = None,
    authorized_user_id: UUID | None = None,
    authorization_generation: str | None = None,
    preflight: PreflightCheck | None = None,
) -> ExecutionStatus | None:
    """Claim one extract_contract_items job and finish it through the fake callback.

    This entry is not used by the cleanup poll. A terminal failure does not
    update a verification task.
    """

    return run_agent_iteration(
        factory,
        worker_id,
        now,
        source_text="",
        callback=bind_contract_callback(callback),
        clock=clock,
        on_terminal_failure=None,
        task_types=("extract_contract_items",),
        authorized_user_id=authorized_user_id,
        authorization_generation=authorization_generation,
        preflight=preflight,
    )


def run_commitments_iteration(
    factory: sessionmaker[Session],
    worker_id: str,
    now: datetime,
    *,
    clock: Callable[[], datetime] | None = None,
    authorized_user_id: UUID | None = None,
    authorization_generation: str | None = None,
    preflight: PreflightCheck | None = None,
) -> ExecutionStatus | None:
    """Claim one extract_commitments job and store the filtered claims on that job.

    This entry is not used by the cleanup poll. A terminal failure does not
    write a business table.
    """

    return run_agent_iteration(
        factory,
        worker_id,
        now,
        source_text="",
        callback=save_commitment_result,
        clock=clock,
        on_terminal_failure=None,
        task_types=("extract_commitments",),
        authorized_user_id=authorized_user_id,
        authorization_generation=authorization_generation,
        preflight=preflight,
    )


def run_iteration(
    factory: sessionmaker[Session],
    worker_id: str,
    now: datetime,
    task_types: tuple[str, ...] | None = None,
    *,
    on_terminal_failure: TerminalFailureCallback | None = None,
) -> None:
    """Reap and claim in one transaction, run the handler, then finish in another.

    File deletion stays outside both transactions. This loop does not renew the
    lease: the cleanup handler is a local delete, and the claim lease is five
    minutes. A delete that outlives the lease is fenced by ``worker_id``.
    """

    claimed, payload, handler = _claim_work(
        factory,
        worker_id,
        now,
        task_types,
        on_terminal_failure=on_terminal_failure,
    )
    if claimed is None or payload is None or handler is None:
        return
    _run_handler(factory, claimed, payload, handler, worker_id, now)


def _claim_work(
    factory: sessionmaker[Session],
    worker_id: str,
    now: datetime,
    task_types: tuple[str, ...] | None = None,
    *,
    on_terminal_failure: TerminalFailureCallback | None = None,
    authorized_user_id: UUID | None = None,
    authorization_generation: str | None = None,
) -> tuple[ClaimedJob | None, dict[str, Any] | None, Callable[..., Any] | None]:
    """Transaction A: reap, claim a registered type, read payload, commit."""

    session = factory()
    claimed: ClaimedJob | None = None
    payload: dict[str, Any] | None = None
    handler: Callable[..., Any] | None = None
    try:
        registered = registered_task_types()
        selected = registered if task_types is None else tuple(
            name for name in task_types if name in registered
        )
        # Never terminal-fail an extract job without its M04 terminal
        # callback. Generic iterations (cleanup/tests) without a callback
        # leave exhausted extract jobs for the extract iteration, which
        # supplies mark_terminal_extraction_failure.
        reap_types = selected
        if on_terminal_failure is None:
            reap_types = tuple(name for name in selected if name != "extract_material")
        reap_expired(
            session,
            now,
            task_types=reap_types,
            on_terminal_failure=on_terminal_failure,
        )
        if selected:
            claimed = claim(
                session,
                worker_id,
                selected,
                now,
                authorized_user_id=authorized_user_id,
                authorization_generation=authorization_generation,
            )
        if claimed is None:
            session.commit()
            return None, None, None
        handler = get_handler(claimed.task_type)
        if handler is None:
            session.rollback()
            logger.error(
                "worker skipped claim; no handler task_type=%s job_id=%s",
                claimed.task_type,
                claimed.id,
            )
            return None, None, None
        try:
            payload = load_job_payload(session, claimed.id)
        except Exception as exc:
            session.rollback()
            logger.error("worker payload read failed: %s", type(exc).__name__)
            return None, None, None
        session.commit()
        return claimed, payload, handler
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _run_handler(
    factory: sessionmaker[Session],
    claimed: ClaimedJob,
    payload: Mapping[str, Any],
    handler: Callable[..., Any],
    worker_id: str,
    now: datetime,
) -> None:
    """Run the handler with no database transaction, then complete or fail."""

    error: Exception | None = None
    try:
        handler(payload)
    except Exception as exc:
        error = exc
        logger.error("worker handler failed: %s", type(exc).__name__)
    retryable = not isinstance(error, CleanupTargetInvalid)
    error_code = _CLEANUP_TARGET_ERROR if not retryable else _HANDLER_ERROR
    _finish_job(
        factory,
        claimed,
        worker_id,
        now,
        error,
        retryable=retryable,
        error_code=error_code,
    )


def _finish_job(
    factory: sessionmaker[Session],
    claimed: ClaimedJob,
    worker_id: str,
    now: datetime,
    error: Exception | None,
    *,
    retryable: bool = True,
    error_code: str = _HANDLER_ERROR,
) -> None:
    """Transaction B. A rejected fence does not write another status."""

    session = factory()
    try:
        if error is None:
            accepted = complete(session, claimed.id, worker_id, now)
            if not accepted:
                logger.error("worker complete rejected job_id=%s", claimed.id)
        else:
            accepted = fail(
                session,
                claimed.id,
                worker_id,
                error_code,
                type(error).__name__,
                now,
                retryable=retryable,
            )
            if not accepted:
                logger.error("worker fail rejected job_id=%s", claimed.id)
            elif claimed.task_type == _CLEANUP_TASK:
                terminal = not retryable or claimed.attempt >= claimed.max_attempts
                log = logger.error if terminal else logger.warning
                log(
                    "cleanup job failed job_id=%s attempt=%s/%s error=%s terminal=%s",
                    claimed.id,
                    claimed.attempt,
                    claimed.max_attempts,
                    type(error).__name__,
                    terminal,
                )
        session.commit()
    except Exception as exc:
        session.rollback()
        logger.error("worker finish failed: %s", type(exc).__name__)
    finally:
        session.close()


def _worker_id() -> str:
    """Return a unique worker-instance identity for lease fencing.

    PID is deliberately not the identity: containers commonly run every replica
    as PID 1, and a stale replica must never pass another replica's fence merely
    because the numeric PID collides. The PID remains available in process logs.
    """

    return f"worker-{uuid4().hex}"[:64]


def run_worker_round(
    factory: sessionmaker[Session],
    worker_id: str,
    now: datetime,
    *,
    claim_callback: ResultCallback | None = None,
    contract_callback: ContractCallback | None = None,
    authorized_user_id: UUID | None = None,
    authorization_generation: str | None = None,
    preflight: PreflightCheck | None = None,
) -> None:
    """Run cleanup, material extraction, and wired claim/contract jobs.

    A callback is required before claiming its task type. Without it those
    jobs stay queued rather than being marked succeeded without persistence.
    Model task types require an authorized bound user and config generation.
    """

    run_iteration(factory, worker_id, now, ("cleanup_material_file",))
    run_extract_iteration(
        factory,
        worker_id,
        now,
        authorized_user_id=authorized_user_id,
        authorization_generation=authorization_generation,
        preflight=preflight,
    )
    if claim_callback is not None:
        run_claim_iteration(
            factory,
            worker_id,
            now,
            callback=claim_callback,
            authorized_user_id=authorized_user_id,
            authorization_generation=authorization_generation,
            preflight=preflight,
        )
    if contract_callback is not None:
        run_contract_iteration(
            factory,
            worker_id,
            now,
            callback=contract_callback,
            authorized_user_id=authorized_user_id,
            authorization_generation=authorization_generation,
            preflight=preflight,
        )


def run_managed_iteration(
    factory: sessionmaker[Session],
    worker_id: str,
    now: datetime,
    *,
    state: ManagedAIState,
    preflight: PreflightCheck,
) -> None:
    """Run non-model cleanup always, then authorized model rounds if ready.

    The model rounds are skipped entirely when the local AI config is disabled,
    unbound, or unreadable; cleanup remains independent.
    """

    run_iteration(factory, worker_id, now, ("cleanup_material_file",))
    if not state.valid or state.bound_user_id is None or state.config_generation is None:
        return
    run_extract_iteration(
        factory,
        worker_id,
        now,
        authorized_user_id=state.bound_user_id,
        authorization_generation=state.config_generation,
        preflight=preflight,
    )
    run_claim_iteration(
        factory,
        worker_id,
        now,
        callback=persist_from_job,
        authorized_user_id=state.bound_user_id,
        authorization_generation=state.config_generation,
        preflight=preflight,
    )
    run_contract_iteration(
        factory,
        worker_id,
        now,
        callback=persist_contract_items,
        authorized_user_id=state.bound_user_id,
        authorization_generation=state.config_generation,
        preflight=preflight,
    )


def run_managed_worker(
    settings: Settings,
    factory: sessionmaker[Session],
    worker_id: str,
    *,
    test_mock_base_url: str | None = None,
) -> None:
    """Personal/P3.2 controlled Worker loop with heartbeat and graceful stop.

    ``test_mock_base_url`` is an explicit test-only CLI mechanism. It is only
    honored with APP_ENV=test, a loopback explicit-port URL, and a synthetic
    test key; formal Start.bat/worker.env never pass it.
    """

    started_at = utc_now()
    heartbeat = HeartbeatThread(settings, worker_id, started_at)
    stop_event = threading.Event()

    def _request_stop(signum: int, _frame: Any) -> None:
        logger.info("worker stop requested signal=%s", signum)
        stop_event.set()

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        signum = getattr(signal, name, None)
        if signum is not None:
            try:
                signal.signal(signum, _request_stop)
            except (OSError, ValueError):
                pass

    register_worker_handlers(settings, factory)
    preflight = make_managed_preflight(
        factory,
        settings,
        test_mock_base_url=test_mock_base_url,
    )
    state = load_managed_state(
        factory,
        settings,
        test_mock_base_url=test_mock_base_url,
    )
    heartbeat.set_state(state)
    heartbeat.start()
    signature = ""
    logger.info(
        "managed worker started worker_id=%s ai_state=%s", worker_id, state.code
    )
    try:
        while not stop_event.is_set():
            try:
                state = load_managed_state(
                    factory,
                    settings,
                    test_mock_base_url=test_mock_base_url,
                )
                if state.valid:
                    current_signature = runtime_signature(state)
                    if current_signature != signature:
                        try:
                            register_managed_model_handlers(
                                factory,
                                settings,
                                state,
                                test_mock_base_url=test_mock_base_url,
                            )
                        except Exception as exc:  # noqa: BLE001
                            logger.error(
                                "managed model handlers unavailable: %s",
                                type(exc).__name__,
                            )
                            state = ManagedAIState(valid=False, code="config_invalid")
                            signature = ""
                        else:
                            signature = current_signature
                            logger.info(
                                "managed model handlers enabled model=%s bound_user=%s tasks=%s",
                                state.model,
                                state.bound_user_id,
                                ",".join(registered_task_types()),
                            )
                else:
                    signature = ""
                heartbeat.set_state(state)
                run_managed_iteration(
                    factory,
                    worker_id,
                    utc_now(),
                    state=state,
                    preflight=preflight,
                )
            except Exception as exc:  # noqa: BLE001 - loop must stay alive for cleanup
                logger.error("managed worker iteration failed: %s", type(exc).__name__)
            if stop_event.wait(_POLL_SECONDS):
                break
    finally:
        heartbeat.stop()
        logger.info("managed worker stopped worker_id=%s", worker_id)


async def _run_until_stopped(factory: sessionmaker[Session], worker_id: str) -> None:
    while True:
        try:
            run_worker_round(
                factory,
                worker_id,
                utc_now(),
                claim_callback=persist_from_job,
                contract_callback=persist_contract_items,
            )
        except Exception as exc:
            logger.error("worker iteration failed: %s", type(exc).__name__)
        await asyncio.sleep(_POLL_SECONDS)


def _build_main_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.worker_main",
        description=(
            "Run the controlled RentMate Worker. Requires an explicit --env-file "
            "(runtime/worker.env); the repository root .env is never read."
        ),
    )
    parser.add_argument(
        "--env-file",
        required=True,
        help="Explicit worker.env path (DATABASE_URL/STORAGE_DIR/AI_CONFIG_DIR/AI_SECRETS_DIR).",
    )
    parser.add_argument(
        "--managed",
        action="store_true",
        help="Run in personal controlled mode (accepted for clarity; explicit env file is always managed).",
    )
    parser.add_argument(
        "--test-mock-base-url",
        default=None,
        help=(
            "TEST ONLY: explicit loopback mock model base URL "
            "(requires APP_ENV=test and a synthetic sk-synthetic- key; "
            "never set by Start.bat or formal personal configuration)."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    configure_logging()
    parser = _build_main_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        settings = load_settings_from_file(args.env_file)
    except Exception as exc:  # noqa: BLE001
        logger.error("worker configuration error: %s", type(exc).__name__)
        print(
            f"[RentMate] Worker configuration error: cannot load explicit env file ({type(exc).__name__})",
            file=sys.stderr,
        )
        return 2
    if not settings.ai_config_dir.strip() or not settings.ai_secrets_dir.strip():
        logger.error("worker configuration error: AI_CONFIG_DIR and AI_SECRETS_DIR are required")
        print(
            "[RentMate] Worker configuration error: AI_CONFIG_DIR and AI_SECRETS_DIR are required",
            file=sys.stderr,
        )
        return 2
    try:
        database_url = worker_database_url(settings)
    except Exception:  # noqa: BLE001
        logger.error("worker configuration error: invalid DATABASE_URL")
        print("[RentMate] Worker configuration error: invalid DATABASE_URL", file=sys.stderr)
        return 2
    engine = create_db_engine(database_url)
    factory = create_session_factory(engine)
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        logger.info("worker database target %s", public_database_target(database_url))
        logger.info("worker storage %s", settings.storage_path)
        run_managed_worker(
            settings,
            factory,
            _worker_id(),
            test_mock_base_url=args.test_mock_base_url,
        )
        return 0
    except Exception as exc:  # noqa: BLE001
        logger.error("managed worker failed: %s", type(exc).__name__)
        print(f"[RentMate] Worker failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()

if __name__ == "__main__":
    main()
