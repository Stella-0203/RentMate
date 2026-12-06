"""Readiness (``/healthz``) and liveness (``/livez``) probes.

``/healthz`` uses an isolated, bounded probe engine; ``/livez`` touches neither
the database nor the storage directory, so it only answers when the event loop
and process are responsive.
"""

import logging
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import Engine, text

from app.core.settings import Settings

router = APIRouter()
logger = logging.getLogger("rentmate.health")


def probe_database(engine: Engine) -> str:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as exc:
        logger.warning("database probe failed: %s", type(exc).__name__)
        return "error"
    return "ok"


def probe_storage(path: Path) -> str:
    directory = path
    probe = directory / ".write_probe"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        logger.warning("storage probe failed: %s", type(exc).__name__)
        return "error"
    return "ok"


@router.get("/livez")
async def livez() -> JSONResponse:
    """Process/event-loop liveness only: no database, no storage probe."""

    return JSONResponse(status_code=200, content={"status": "ok"})


@router.get("/healthz")
def healthz(request: Request) -> JSONResponse:
    settings: Settings = request.app.state.settings
    engine = getattr(request.app.state, "health_engine", request.app.state.engine)
    database = probe_database(engine)
    storage = probe_storage(settings.storage_path)
    healthy = database == "ok" and storage == "ok"
    return JSONResponse(
        status_code=200 if healthy else 503,
        content={
            "status": "ok" if healthy else "degraded",
            "checks": {"database": database, "storage": storage},
        },
    )
