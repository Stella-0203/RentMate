"""Temporary test wiring for M02/M03.

Kept in a separate module so app/main.py and tests/conftest.py stay untouched:
the project owner will mount the routers at /api/v1 when all modules are ready.

All helpers talk to the local PostgreSQL database configured by conftest.py.
Rows are cleaned up by email/name prefix so tests remain repeatable.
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
from app.modules.identity.schemas import CurrentUser
from app.modules.identity.sessions import CSRF_COOKIE, CSRF_HEADER
from app.modules.planning.api import router as planning_router
from app.modules.property.api import router as property_router
from app.shared.errors import register_exception_handlers

EMAIL_SUFFIX = "@m02m03-test.example.com"
CSRF_VALUE = "test-csrf-token"
STATUS_EMAIL = "m02m03-status@example.com"


def new_user() -> CurrentUser:
    return CurrentUser(
        id=uuid.uuid4(),
        email=f"user-{uuid.uuid4()}{EMAIL_SUFFIX}",
        display_name="Tester",
        role="user",
        created_at=datetime.now(timezone.utc),
    )


def provision_user(user: CurrentUser, *, password_hash: str | None = None) -> None:
    """Insert a real users row so FK constraints on plans/items are satisfied."""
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
                    "hash": password_hash or "test-only-not-a-real-hash",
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
    """Create an app with M02/M03 routers mounted and a fake current user."""
    configure_logging()
    settings = _settings(tmp_path)
    application = FastAPI(title="RentMate-M02M03-Test")
    application.state.settings = settings
    from app.db.session import create_db_engine, create_session_factory

    engine = create_db_engine(settings.database_url)
    application.state.engine = engine
    application.state.session_factory = create_session_factory(engine)
    register_exception_handlers(application)
    application.include_router(planning_router, prefix="/api/v1")
    application.include_router(property_router, prefix="/api/v1")

    async def fake_current_user() -> CurrentUser:
        return user

    from app.modules.identity.api import get_current_user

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
    """Remove every row created by these tests, in FK-safe order."""
    engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    try:
        with engine.begin() as db:
            db.execute(
                text(
                    """
                    DELETE FROM difference_records
                    WHERE item_id IN (
                      SELECT id FROM information_items
                      WHERE property_id IN (
                        SELECT p.id FROM properties p
                        JOIN rental_plans rp ON rp.id = p.plan_id
                        WHERE rp.name LIKE 'm02m03-%'
                      )
                    )
                    """
                )
            )
            db.execute(
                text(
                    """
                    DELETE FROM source_assertions
                    WHERE item_id IN (
                      SELECT id FROM information_items
                      WHERE property_id IN (
                        SELECT p.id FROM properties p
                        JOIN rental_plans rp ON rp.id = p.plan_id
                        WHERE rp.name LIKE 'm02m03-%'
                      )
                    )
                    """
                )
            )
            db.execute(
                text(
                    """
                    DELETE FROM information_items
                    WHERE property_id IN (
                      SELECT p.id FROM properties p
                      JOIN rental_plans rp ON rp.id = p.plan_id
                      WHERE rp.name LIKE 'm02m03-%'
                    )
                    """
                )
            )
            db.execute(
                text(
                    """
                    DELETE FROM material_links
                    WHERE target_type = 'property' AND target_id IN (
                      SELECT p.id FROM properties p
                      JOIN rental_plans rp ON rp.id = p.plan_id
                      WHERE rp.name LIKE 'm02m03-%'
                    )
                    """
                )
            )
            db.execute(
                text(
                    """
                    DELETE FROM requirements
                    WHERE plan_id IN (SELECT id FROM rental_plans WHERE name LIKE 'm02m03-%')
                    """
                )
            )
            db.execute(
                text(
                    """
                    DELETE FROM properties
                    WHERE plan_id IN (SELECT id FROM rental_plans WHERE name LIKE 'm02m03-%')
                    """
                )
            )
            db.execute(
                text(
                    """
                    DELETE FROM materials
                    WHERE plan_id IN (SELECT id FROM rental_plans WHERE name LIKE 'm02m03-%')
                    """
                )
            )
            db.execute(text("DELETE FROM rental_plans WHERE name LIKE 'm02m03-%'"))
            db.execute(text("DELETE FROM users WHERE email LIKE :pattern"), {"pattern": f"%{EMAIL_SUFFIX}"})
    finally:
        engine.dispose()
