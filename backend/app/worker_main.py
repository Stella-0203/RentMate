"""Worker process entry: ``python -m app.worker_main``.

The process reaps expired leases and claims only registered task types.
Agent-1 registers no handlers, so it does not claim or run jobs.
"""

import asyncio
import logging
import os
from datetime import datetime, timezone

from sqlalchemy.orm import Session, sessionmaker

from app.core.logging import configure_logging
from app.core.settings import Settings, get_settings
from app.db.session import create_db_engine, create_session_factory, database_url_or_raise, public_database_target
from app.modules.agent.jobs import claim, reap_expired, registered_task_types

logger = logging.getLogger("rentmate.worker")
_POLL_SECONDS = 1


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


def run_iteration(factory: sessionmaker[Session], worker_id: str, now: datetime) -> None:
    """Reap expired leases, then claim a registered type. Commit only this unit of work."""

    session = factory()
    try:
        reap_expired(session, now)
        task_types = registered_task_types()
        if task_types:
            claim(session, worker_id, task_types, now)
        session.commit()
    except Exception:
        session.rollback()
        raise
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
