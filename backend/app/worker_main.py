"""Worker process entry: ``python -m app.worker_main``.

Sprint 0 loads configuration and then waits. It does not claim or execute jobs.
"""

import asyncio
import logging

from app.core.logging import configure_logging
from app.core.settings import Settings, get_settings
from app.db.session import database_url_or_raise, public_database_target

logger = logging.getLogger("rentmate.worker")


def worker_database_url(settings: Settings) -> str:
    """Application database only. Migrations keep DATABASE_URL_MIGRATOR."""
    return database_url_or_raise(settings.database_url)


def describe_worker(settings: Settings) -> str:
    absolute = settings.session_absolute_ttl_seconds
    idle = settings.session_idle_ttl_seconds
    absolute_text = "unset" if absolute is None else str(absolute)
    idle_text = "unset" if idle is None else str(idle)
    return (
        "idle: no job handlers registered; "
        f"llm_enabled={settings.llm_enabled}; "
        f"llm_api_key_present={bool(settings.llm_api_key)}; "
        f"session_absolute_ttl_seconds={absolute_text}; "
        f"session_idle_ttl_seconds={idle_text}"
    )


async def _wait_until_stopped() -> None:
    while True:
        await asyncio.sleep(3600)


def main() -> None:
    configure_logging()
    settings = get_settings()
    database_url = worker_database_url(settings)
    logger.info("worker database target %s", public_database_target(database_url))
    logger.info("worker storage %s", settings.storage_path)
    logger.info("worker %s", describe_worker(settings))
    try:
        asyncio.run(_wait_until_stopped())
    except KeyboardInterrupt:
        logger.info("worker stopped")


if __name__ == "__main__":
    main()
