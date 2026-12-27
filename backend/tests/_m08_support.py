"""Test wiring for M08 verification API routes.

The real 0011 schema is required. The helper mounts only the routers needed by
the M08 flows: planning/property for ownership, archive/items for contract
materials and archive Items, and verification for VER-01..07.
"""

import os
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.core.logging import configure_logging
from app.db.session import create_db_engine, create_session_factory
from app.modules.archive.api import router as archive_router
from app.modules.archive.items_api import router as items_router
from app.modules.agent.api import router as job_router
from app.modules.identity.api import get_current_user
from app.modules.identity.schemas import CurrentUser
from app.modules.planning.api import router as planning_router
from app.modules.property.api import router as property_router
from app.modules.verification.api import router as verification_router
from app.shared.errors import register_exception_handlers
from tests._m06_support import (
    EMAIL_SUFFIX,
    _settings,
    csrf_cookies,
    csrf_headers,
    db_session,
    new_user,
    provision_user,
)

__all__ = [
    "EMAIL_SUFFIX",
    "api_client",
    "csrf_cookies",
    "csrf_headers",
    "db_session",
    "new_user",
    "provision_user",
    "purge",
    "unauthenticated_client",
    "verify_m08_tables",
]

_PREFIX = "m08-api-"


def verify_m08_tables() -> None:
    engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    try:
        with engine.connect() as db:
            database = db.execute(text("SELECT current_database()")).scalar_one()
            version = db.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            present = set(
                db.execute(
                    text(
                        "SELECT tablename FROM pg_tables WHERE schemaname='public' "
                        "AND tablename IN ('verification_tasks','verification_items')"
                    )
                ).scalars()
            )
            if database != "rentmate_test":
                raise RuntimeError(f"M08 API tests must run on rentmate_test, got {database}")
            if version not in {"0012_verification_recheck", "0013_contract_job_unique", "0014_comparison", "0015_comparison_idempotency", "0016_role_grants", "0017_extract_job_active", "0018_ai_task_authorization"}:
                raise RuntimeError(
                    f"M08 API tests require 0012_verification_recheck or newer, got {version}; "
                    "run 'alembic upgrade head' on the test DB first"
                )
            missing = {"verification_tasks", "verification_items"} - present
            if missing:
                raise RuntimeError(f"real tables missing {sorted(missing)}")
    finally:
        engine.dispose()


def build_app(tmp_path, user: CurrentUser | None = None) -> FastAPI:
    configure_logging()
    settings = _settings(tmp_path)
    application = FastAPI(title="RentMate-M08-Test")
    application.state.settings = settings
    engine = create_db_engine(settings.database_url)
    application.state.engine = engine
    application.state.session_factory = create_session_factory(engine)
    register_exception_handlers(application)
    application.include_router(planning_router, prefix="/api/v1")
    application.include_router(property_router, prefix="/api/v1")
    application.include_router(archive_router, prefix="/api/v1")
    application.include_router(items_router, prefix="/api/v1")
    application.include_router(verification_router, prefix="/api/v1")
    application.include_router(job_router, prefix="/api/v1")

    if user is not None:
        async def fake_current_user() -> CurrentUser:
            return user

        application.dependency_overrides[get_current_user] = fake_current_user
    return application


def api_client(tmp_path, user: CurrentUser) -> TestClient:
    return TestClient(build_app(tmp_path, user))


def unauthenticated_client(tmp_path) -> TestClient:
    return TestClient(build_app(tmp_path, None))


def purge() -> None:
    """Remove M08 API test data in FK-safe order."""

    engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    try:
        with engine.begin() as db:
            db.execute(text("SET LOCAL rentmate.history_maintenance = 'on'"))
            db.execute(
                text(
                    "DELETE FROM verification_items WHERE task_id IN "
                    "(SELECT id FROM verification_tasks WHERE property_id IN "
                    "(SELECT id FROM properties WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE :pattern)))"
                ),
                {"pattern": f"{_PREFIX}%"},
            )
            db.execute(
                text(
                    "DELETE FROM verification_tasks WHERE property_id IN "
                    "(SELECT id FROM properties WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE :pattern))"
                ),
                {"pattern": f"{_PREFIX}%"},
            )
            db.execute(
                text(
                    "DELETE FROM material_links WHERE material_id IN "
                    "(SELECT id FROM materials WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE :pattern))"
                ),
                {"pattern": f"{_PREFIX}%"},
            )
            db.execute(
                text(
                    "DELETE FROM information_history WHERE item_id IN "
                    "(SELECT id FROM information_items WHERE property_id IN "
                    "(SELECT id FROM properties WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE :pattern)))"
                ),
                {"pattern": f"{_PREFIX}%"},
            )
            db.execute(
                text(
                    "DELETE FROM source_assertions WHERE item_id IN "
                    "(SELECT id FROM information_items WHERE property_id IN "
                    "(SELECT id FROM properties WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE :pattern)))"
                ),
                {"pattern": f"{_PREFIX}%"},
            )
            db.execute(
                text(
                    "DELETE FROM information_items WHERE property_id IN "
                    "(SELECT id FROM properties WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE :pattern))"
                ),
                {"pattern": f"{_PREFIX}%"},
            )
            db.execute(
                text(
                    "DELETE FROM agent_jobs WHERE user_id IN "
                    "(SELECT id FROM users WHERE email LIKE :pattern)"
                ),
                {"pattern": f"%{EMAIL_SUFFIX}"},
            )
            db.execute(
                text(
                    "DELETE FROM properties WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE :pattern)"
                ),
                {"pattern": f"{_PREFIX}%"},
            )
            db.execute(
                text(
                    "DELETE FROM materials WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE :pattern)"
                ),
                {"pattern": f"{_PREFIX}%"},
            )
            db.execute(
                text("DELETE FROM rental_plans WHERE name LIKE :pattern"),
                {"pattern": f"{_PREFIX}%"},
            )
            db.execute(
                text("DELETE FROM users WHERE email LIKE :pattern"),
                {"pattern": f"%{EMAIL_SUFFIX}"},
            )
    finally:
        engine.dispose()
