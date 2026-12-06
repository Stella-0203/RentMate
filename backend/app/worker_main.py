"""Worker process entry: ``python -m app.worker_main``.

The process reaps expired leases and runs handlers for registered task types.
Importing this module does not register a handler. ``main`` registers the
cleanup handler before the first claim.
"""

import asyncio
import logging
from uuid import UUID, uuid4
from collections.abc import Callable, Mapping
from datetime import datetime
from importlib.util import find_spec
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.core.logging import configure_logging
from app.core.settings import Settings, get_settings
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
    ResultCallback,
    TerminalFailureCallback,
    execute_claimed,
)
from app.modules.agent.extract import (
    make_extract_material_handler,
    mark_terminal_extraction_failure,
    persist_extracted_candidates,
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
) -> ExecutionStatus | None:
    """Claim one registered agent handler, then finish it through the execution fence.

    The cleanup loop stays on ``run_iteration``. This entry is for handlers that
    return ``HandlerResult``. Renewal happens only when that handler calls the
    supplied function, in its own short transaction.

    ``now`` is only the claim and reap time. After the handler returns, the
    fence uses ``clock`` or the current UTC time. It does not reuse ``now``.
    """

    claimed, payload, handler = _claim_work(
        factory,
        worker_id,
        now,
        task_types,
        on_terminal_failure=on_terminal_failure,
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
    )


def run_extract_iteration(
    factory: sessionmaker[Session],
    worker_id: str,
    now: datetime,
    *,
    clock: Callable[[], datetime] | None = None,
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
    )


def run_organize_iteration(
    factory: sessionmaker[Session],
    worker_id: str,
    now: datetime,
    *,
    callback: OrganizeCallback,
    clock: Callable[[], datetime] | None = None,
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
    )


def run_claim_iteration(
    factory: sessionmaker[Session],
    worker_id: str,
    now: datetime,
    *,
    callback: ResultCallback,
    clock: Callable[[], datetime] | None = None,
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
    )


def run_contract_iteration(
    factory: sessionmaker[Session],
    worker_id: str,
    now: datetime,
    *,
    callback: ContractCallback,
    clock: Callable[[], datetime] | None = None,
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
    )


def run_commitments_iteration(
    factory: sessionmaker[Session],
    worker_id: str,
    now: datetime,
    *,
    clock: Callable[[], datetime] | None = None,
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
            claimed = claim(session, worker_id, selected, now)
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
) -> None:
    """Run cleanup, material extraction, and wired claim/contract jobs.

    A callback is required before claiming its task type. Without it those
    jobs stay queued rather than being marked succeeded without persistence.
    """

    run_iteration(factory, worker_id, now, ("cleanup_material_file",))
    run_extract_iteration(factory, worker_id, now)
    if claim_callback is not None:
        run_claim_iteration(factory, worker_id, now, callback=claim_callback)
    if contract_callback is not None:
        run_contract_iteration(factory, worker_id, now, callback=contract_callback)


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


def main() -> None:
    configure_logging()
    settings = get_settings()
    database_url = worker_database_url(settings)
    try:
        model = build_model_completion(settings)
    except RuntimeError as exc:
        logger.error("worker configuration error: %s", exc)
        raise
    if model is not None and find_spec("openai") is None:
        message = "LLM_ENABLED=true but the openai package is not installed"
        logger.error("worker configuration error: %s", message)
        raise RuntimeError(message)
    engine = create_db_engine(database_url)
    factory = create_session_factory(engine)
    register_worker_handlers(settings, factory)
    register_agent_handlers(factory, settings, model)
    ensure_extract_handler(model)
    logger.info("worker database target %s", public_database_target(database_url))
    logger.info("worker storage %s", settings.storage_path)
    logger.info("worker %s", describe_worker(settings))
    try:
        asyncio.run(_run_until_stopped(factory, _worker_id()))
    except KeyboardInterrupt:
        logger.info("worker stopped")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
