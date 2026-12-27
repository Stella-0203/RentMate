"""Test wiring for M09 issue API and transactions.

Issue tables come from the real 0008 migration. This module mounts only
planning, property, and issue routers; it does not depend on communication/M06.
"""

import os
from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.core.logging import configure_logging
from app.modules.identity.api import get_current_user
from app.modules.identity.schemas import CurrentUser
from app.modules.issue.api import router as issue_router
from app.modules.planning.api import router as planning_router
from app.modules.property.api import router as property_router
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
    "verify_m09_tables",
]


def verify_m09_tables() -> None:
    engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    try:
        with engine.connect() as db:
            database = db.execute(text("SELECT current_database()")).scalar_one()
            version = db.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            present = set(
                db.execute(
                    text(
                        "SELECT tablename FROM pg_tables WHERE schemaname='public' "
                        "AND tablename IN ('issues','issue_links','issue_logs')"
                    )
                ).scalars()
            )
            missing = {"issues", "issue_links", "issue_logs"} - present
            if database != "rentmate_test":
                raise RuntimeError(f"M09 tests must run on rentmate_test, got {database}")
            if version not in {"0008_issues", "0009_material_stored_status", "0010_extracted_claims", "0011_verification", "0012_verification_recheck", "0013_contract_job_unique", "0014_comparison", "0015_comparison_idempotency", "0016_role_grants", "0017_extract_job_active", "0018_ai_task_authorization"}:
                raise RuntimeError(
                    f"M09 tests require 0008_issues or newer, got {version}; "
                    "run 'alembic upgrade head' on the test DB first"
                )
            if missing:
                raise RuntimeError(
                    f"real tables missing {sorted(missing)}; "
                    "run 'alembic upgrade head' on the test DB first"
                )
    finally:
        engine.dispose()


def build_app(tmp_path, user: CurrentUser) -> FastAPI:
    configure_logging()
    settings = _settings(tmp_path)
    application = FastAPI(title="RentMate-M09-Test")
    application.state.settings = settings
    from app.db.session import create_db_engine, create_session_factory

    engine = create_db_engine(settings.database_url)
    application.state.engine = engine
    application.state.session_factory = create_session_factory(engine)
    register_exception_handlers(application)
    application.include_router(planning_router, prefix="/api/v1")
    application.include_router(property_router, prefix="/api/v1")
    application.include_router(issue_router, prefix="/api/v1")

    async def fake_current_user() -> CurrentUser:
        return user

    application.dependency_overrides[get_current_user] = fake_current_user
    return application


def api_client(tmp_path, user: CurrentUser) -> TestClient:
    return TestClient(build_app(tmp_path, user))


@contextmanager
def _db() -> Iterator:
    engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def purge() -> None:
    """Remove M09 test data in FK-safe order."""
    engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    try:
        with engine.begin() as db:
            db.execute(text("SET LOCAL rentmate.history_maintenance = 'on'"))
            db.execute(
                text(
                    "DELETE FROM issue_links WHERE issue_id IN "
                    "(SELECT id FROM issues WHERE property_id IN "
                    "(SELECT id FROM properties WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE 'm06m09-%')))"
                )
            )
            db.execute(
                text(
                    "DELETE FROM issue_logs WHERE issue_id IN "
                    "(SELECT id FROM issues WHERE property_id IN "
                    "(SELECT id FROM properties WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE 'm06m09-%')))"
                )
            )
            db.execute(
                text(
                    "DELETE FROM issues WHERE property_id IN "
                    "(SELECT id FROM properties WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE 'm06m09-%'))"
                )
            )
            db.execute(
                text(
                    "DELETE FROM material_links WHERE material_id IN "
                    "(SELECT id FROM materials WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE 'm06m09-%'))"
                )
            )
            db.execute(
                text(
                    "DELETE FROM source_assertions WHERE item_id IN "
                    "(SELECT id FROM information_items WHERE property_id IN "
                    "(SELECT id FROM properties WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE 'm06m09-%')))"
                )
            )
            db.execute(
                text(
                    "DELETE FROM information_items WHERE property_id IN "
                    "(SELECT id FROM properties WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE 'm06m09-%'))"
                )
            )
            db.execute(
                text(
                    "DELETE FROM viewing_observations WHERE viewing_record_id IN "
                    "(SELECT id FROM viewing_records WHERE property_id IN "
                    "(SELECT id FROM properties WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE 'm06m09-%')))"
                )
            )
            db.execute(
                text(
                    "DELETE FROM viewing_records WHERE property_id IN "
                    "(SELECT id FROM properties WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE 'm06m09-%'))"
                )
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
                    "(SELECT id FROM rental_plans WHERE name LIKE 'm06m09-%')"
                )
            )
            db.execute(
                text(
                    "DELETE FROM materials WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE 'm06m09-%')"
                )
            )
            db.execute(text("DELETE FROM rental_plans WHERE name LIKE 'm06m09-%'"))
            db.execute(
                text("DELETE FROM users WHERE email LIKE :pattern"),
                {"pattern": f"%{EMAIL_SUFFIX}"},
            )
    finally:
        engine.dispose()
