"""Application factory (API + optional production static frontend)."""

import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from app.core.logging import configure_logging
from app.core.settings import Settings, get_settings
from app.db.session import (
    create_db_engine,
    create_health_engine,
    create_session_factory,
    database_url_or_raise,
)
from app.health import router as health_router
from app.modules.admin.api import router as admin_router
from app.modules.agent.ai_api import router as ai_router
from app.modules.agent.api import router as job_router
from app.modules.archive.api import router as archive_router
from app.modules.archive.items_api import router as items_router
from app.modules.archive.parse import ParsePool
from app.modules.communication.api import router as communication_router
from app.modules.comparison.api import router as comparison_router
from app.modules.extraction.api import router as extraction_router
from app.modules.identity.api import router as auth_router
from app.modules.issue.api import router as issue_router
from app.modules.planning.api import router as planning_router
from app.modules.property.api import router as property_router
from app.modules.verification.api import router as verification_router
from app.modules.viewing.api import router as viewing_router
from app.shared.errors import register_exception_handlers
from app.shared.frontend_static import (
    FrontendSpaMiddleware,
    mount_frontend_static,
    require_frontend_static,
)
from app.shared.origin import OriginValidationMiddleware
from app.shared.request_context import RequestContextMiddleware


_VERSION_FILE = Path(__file__).resolve().parents[2] / "VERSION"
_FALLBACK_VERSION = "1.0.0"


def product_version() -> str:
    """Return the product release version from the repository/package VERSION file."""

    try:
        text = _VERSION_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return _FALLBACK_VERSION
    return text if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", text) else _FALLBACK_VERSION


@asynccontextmanager
async def _lifespan(app: FastAPI):
    settings: Settings = app.state.settings
    settings.storage_path.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(settings.database_url)
    app.state.engine = engine
    app.state.session_factory = create_session_factory(engine)
    health_engine = create_health_engine(settings.database_url)
    app.state.health_engine = health_engine
    app.state.parse_pool = ParsePool(
        max_concurrency=settings.parse_max_concurrency,
        queue_timeout_seconds=settings.parse_queue_timeout_seconds,
    )
    try:
        yield
    finally:
        app.state.parse_pool.shutdown()
        health_engine.dispose()
        engine.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings or get_settings()
    database_url_or_raise(resolved.database_url)
    if resolved.database_url_migrator:
        database_url_or_raise(resolved.database_url_migrator)
    allowed_origins = resolved.allowed_origin_list
    if not allowed_origins:
        raise RuntimeError(
            "ALLOWED_ORIGINS must list at least one origin; "
            "an empty allowlist is not a disabled check"
        )
    frontend = require_frontend_static(resolved) if resolved.is_production else None
    configure_logging()
    app = FastAPI(title="RentMate", version=product_version(), lifespan=_lifespan)
    app.state.settings = resolved
    app.state.frontend_static = frontend
    # Last added is outermost: RequestContext assigns request_id before the
    # origin guard rejects an unsafe request. The SPA middleware is innermost
    # so page navigations still pass through the request context and origin
    # guard, and only GET/HEAD page paths reach it.
    if frontend is not None:
        app.add_middleware(FrontendSpaMiddleware, frontend=frontend)
    app.add_middleware(OriginValidationMiddleware, allowed_origins=allowed_origins)
    app.add_middleware(RequestContextMiddleware)
    register_exception_handlers(app)
    app.include_router(health_router)
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(planning_router, prefix="/api/v1")
    app.include_router(property_router, prefix="/api/v1")
    app.include_router(archive_router, prefix="/api/v1")
    app.include_router(items_router, prefix="/api/v1")
    app.include_router(communication_router, prefix="/api/v1")
    app.include_router(comparison_router, prefix="/api/v1")
    app.include_router(extraction_router, prefix="/api/v1")
    app.include_router(issue_router, prefix="/api/v1")
    app.include_router(viewing_router, prefix="/api/v1")
    app.include_router(verification_router, prefix="/api/v1")
    app.include_router(job_router, prefix="/api/v1")
    app.include_router(ai_router, prefix="/api/v1")
    app.include_router(admin_router, prefix="/api/v1")
    if frontend is not None:
        mount_frontend_static(app, frontend)
    return app
