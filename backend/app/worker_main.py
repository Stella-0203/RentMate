"""Worker process entry: ``python -m app.worker_main``.

The process reaps expired leases and runs handlers for registered task types.
Importing this module does not register a handler. ``main`` registers the
cleanup handler before the first claim.
"""

import asyncio
import logging
import os
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.core.logging import configure_logging
from app.core.settings import Settings, get_settings
from app.db.session import create_db_engine, create_session_factory, database_url_or_raise, public_database_target
from app.modules.agent.cleanup import make_cleanup_handler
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
)
from app.ports.storage import LocalStorage

logger = logging.getLogger("rentmate.worker")
_POLL_SECONDS = 1
_HANDLER_ERROR = "handler_error"


def worker_database_url(settings: Settings) -> str:
    """Application database only. Migrations keep DATABASE_URL_MIGRATOR."""
    return database_url_or_raise(settings.database_url)


def describe_worker(settings: Settings) -> str:
    absolute = settings.session_absolute_ttl_seconds
    idle = settings.session_idle_ttl_seconds
    absolute_text = "unset" if absolute is None else str(absolute)
    idle_text = "unset" if idle is None else str(idle)
    handlers = "no job handlers registered" if not registered_task_types() else "job handlers registered"
    return (
        f"idle: {handlers}; "
        f"llm_enabled={settings.llm_enabled}; "
        f"llm_api_key_present={bool(settings.llm_api_key)}; "
        f"session_absolute_ttl_seconds={absolute_text}; "
        f"session_idle_ttl_seconds={idle_text}"
    )


def register_worker_handlers(settings: Settings) -> None:
    """Register production handlers. Call this before the poll loop, not at import."""

    storage = LocalStorage(settings.storage_path)
    register_handler("cleanup_material_file", make_cleanup_handler(storage))


def run_iteration(factory: sessionmaker[Session], worker_id: str, now: datetime) -> None:
    """Reap and claim in one transaction, run the handler, then finish in another.

    File deletion stays outside both transactions. This loop does not renew the
    lease: the cleanup handler is a local delete, and the claim lease is five
    minutes. A delete that outlives the lease is fenced by ``worker_id``.
    """

    claimed, payload, handler = _claim_work(factory, worker_id, now)
    if claimed is None or payload is None or handler is None:
        return
    _run_handler(factory, claimed, payload, handler, worker_id, now)


def _claim_work(
    factory: sessionmaker[Session],
    worker_id: str,
    now: datetime,
) -> tuple[ClaimedJob | None, dict[str, Any] | None, Callable[..., Any] | None]:
    """Transaction A: reap, claim a registered type, read payload, commit."""

    session = factory()
    claimed: ClaimedJob | None = None
    payload: dict[str, Any] | None = None
    handler: Callable[..., Any] | None = None
    try:
        reap_expired(session, now)
        task_types = registered_task_types()
        if task_types:
            claimed = claim(session, worker_id, task_types, now)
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
    _finish_job(factory, claimed, worker_id, now, error)


def _finish_job(
    factory: sessionmaker[Session],
    claimed: ClaimedJob,
    worker_id: str,
    now: datetime,
    error: Exception | None,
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
                _HANDLER_ERROR,
                type(error).__name__,
                now,
            )
            if not accepted:
                logger.error("worker fail rejected job_id=%s", claimed.id)
        session.commit()
    except Exception as exc:
        session.rollback()
        logger.error("worker finish failed: %s", type(exc).__name__)
    finally:
        session.close()


def _worker_id() -> str:
    return f"worker-{os.getpid()}"[:64]


async def _run_until_stopped(factory: sessionmaker[Session], worker_id: str) -> None:
    while True:
        try:
            run_iteration(factory, worker_id, datetime.now(timezone.utc))
        except Exception as exc:
            logger.error("worker iteration failed: %s", type(exc).__name__)
        await asyncio.sleep(_POLL_SECONDS)


def main() -> None:
    configure_logging()
    settings = get_settings()
    database_url = worker_database_url(settings)
    register_worker_handlers(settings)
    logger.info("worker database target %s", public_database_target(database_url))
    logger.info("worker storage %s", settings.storage_path)
    logger.info("worker %s", describe_worker(settings))
    engine = create_db_engine(database_url)
    factory = create_session_factory(engine)
    try:
        asyncio.run(_run_until_stopped(factory, _worker_id()))
    except KeyboardInterrupt:
        logger.info("worker stopped")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
