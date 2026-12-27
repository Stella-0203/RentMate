"""Test wiring for M06 only.

communication_* tables come from the real 0007 migration (0008 is a superset).
The test DB must be on 0007_communication_records or newer so append-only
triggers, CHECKs, FKs and indexes are exercised for real. This module does not
import M09 or the issue router; M09 gets its own support when it is ported.
"""

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.core.logging import configure_logging
from app.core.settings import Settings
from app.modules.archive.api import router as archive_router
from app.modules.communication.api import router as communication_router
from app.modules.identity.api import get_current_user
from app.modules.identity.schemas import CurrentUser
from app.modules.identity.sessions import CSRF_COOKIE, CSRF_HEADER
from app.modules.planning.api import router as planning_router
from app.modules.property.api import router as property_router
from app.shared.errors import register_exception_handlers

EMAIL_SUFFIX = "@m06m09-test.example.com"
CSRF_VALUE = "test-csrf-token"


def _verify_real_tables(allowed_revisions: set[str], required_tables: set[str]) -> None:
    """Fail fast unless the isolated DB has an acceptable migration and tables."""
    engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    try:
        with engine.connect() as db:
            database = db.execute(text("SELECT current_database()")).scalar_one()
            version = db.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            present = set(
                db.execute(
                    text(
                        "SELECT tablename FROM pg_tables "
                        "WHERE schemaname='public' AND tablename LIKE 'communication%'"
                    )
                ).scalars()
            )
            missing = required_tables - present
            if database != "rentmate_test":
                raise RuntimeError(
                    f"M06 tests must run on rentmate_test, got {database}"
                )
            if version not in allowed_revisions:
                raise RuntimeError(
                    f"tests require one of {sorted(allowed_revisions)}, got {version}; "
                    "run 'alembic upgrade head' on the test DB first"
                )
            if missing:
                raise RuntimeError(
                    f"real tables missing {sorted(missing)}; "
                    "run 'alembic upgrade head' on the test DB first"
                )
    finally:
        engine.dispose()


def verify_m06_tables() -> None:
    _verify_real_tables(
        {"0007_communication_records", "0008_issues", "0009_material_stored_status", "0010_extracted_claims", "0011_verification", "0012_verification_recheck", "0013_contract_job_unique", "0014_comparison", "0015_comparison_idempotency", "0016_role_grants", "0017_extract_job_active", "0018_ai_task_authorization"},
        {"communication_records", "communication_versions"},
    )


def new_user() -> CurrentUser:
    return CurrentUser(
        id=uuid.uuid4(),
        email=f"user-{uuid.uuid4()}{EMAIL_SUFFIX}",
        display_name="Tester",
        role="user",
        created_at=datetime.now(timezone.utc),
    )


def provision_user(user: CurrentUser) -> None:
    engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    try:
        with engine.begin() as db:
            db.execute(
                text(
                    """
                    INSERT INTO users (id, email, password_hash, display_name, role, status)
                    VALUES (:id, :email, :hash, :name, :role, 'active')
                    ON CONFLICT (id) DO NOTHING
                    """
                ),
                {
                    "id": user.id,
                    "email": user.email,
                    "hash": "test-only-not-a-real-hash",
                    "name": user.display_name,
                    "role": user.role,
                },
            )
    finally:
        engine.dispose()


def csrf_headers() -> dict[str, str]:
    return {CSRF_HEADER: CSRF_VALUE}


def csrf_cookies() -> dict[str, str]:
    return {CSRF_COOKIE: CSRF_VALUE}


def _settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        database_url=os.environ["DATABASE_URL"],
        storage_dir=str(tmp_path / "uploads"),
        llm_enabled=False,
        allow_register=True,
        cookie_secure=False,
        session_absolute_ttl_seconds=None,
        session_idle_ttl_seconds=None,
    )


def build_app(tmp_path, user: CurrentUser) -> FastAPI:
    configure_logging()
    settings = _settings(tmp_path)
    application = FastAPI(title="RentMate-M06M09-Test")
    application.state.settings = settings
    from app.db.session import create_db_engine, create_session_factory

    engine = create_db_engine(settings.database_url)
    application.state.engine = engine
    application.state.session_factory = create_session_factory(engine)
    register_exception_handlers(application)
    application.include_router(planning_router, prefix="/api/v1")
    application.include_router(property_router, prefix="/api/v1")
    application.include_router(archive_router, prefix="/api/v1")
    application.include_router(communication_router, prefix="/api/v1")

    async def fake_current_user() -> CurrentUser:
        return user

    application.dependency_overrides[get_current_user] = fake_current_user
    return application


def api_client(tmp_path, user: CurrentUser) -> TestClient:
    return TestClient(build_app(tmp_path, user))


@contextmanager
def db_session() -> Iterator:
    engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def purge() -> None:
    """Remove rows created by these tests from the real communication tables."""
    engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    try:
        with engine.begin() as db:
            # 0007/0008 install append-only triggers; cleanup needs the same
            # transaction-local maintenance flag used for information_history.
            db.execute(text("SET LOCAL rentmate.history_maintenance = 'on'"))
            db.execute(text("DELETE FROM communication_versions"))
            db.execute(text("DELETE FROM communication_records"))
            db.execute(
                text(
                    "DELETE FROM agent_jobs WHERE user_id IN "
                    "(SELECT id FROM users WHERE email LIKE :pattern)"
                ),
                {"pattern": f"%{EMAIL_SUFFIX}"},
            )
            db.execute(
                text(
                    "DELETE FROM material_links WHERE material_id IN "
                    "(SELECT id FROM materials WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE 'm06m09-%')) "
                    "OR (target_type = 'communication' AND linked_by IN "
                    "(SELECT id FROM users WHERE email LIKE :pattern))"
                ),
                {"pattern": f"%{EMAIL_SUFFIX}"},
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
            db.execute(text("DELETE FROM users WHERE email LIKE :pattern"), {"pattern": f"%{EMAIL_SUFFIX}"})
    finally:
        engine.dispose()
