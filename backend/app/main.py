"""API process entry: ``uvicorn app.main:app``."""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.core.logging import configure_logging
from app.core.settings import Settings, get_settings
from app.db.session import create_db_engine, database_url_or_raise
from app.health import router as health_router


@asynccontextmanager
async def _lifespan(app: FastAPI):
    settings: Settings = app.state.settings
    settings.storage_path.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(settings.database_url)
    app.state.engine = engine
    try:
        yield
    finally:
        engine.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings or get_settings()
    database_url_or_raise(resolved.database_url)
    if resolved.database_url_migrator:
        database_url_or_raise(resolved.database_url_migrator)
    configure_logging()
    app = FastAPI(title="RentMate", version="0.1.0", lifespan=_lifespan)
    app.state.settings = resolved
    app.include_router(health_router)
    return app


app = create_app()
