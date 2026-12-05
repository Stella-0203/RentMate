"""Test wiring for M10 comparison routes.

Planning/property/comparison routes cover the comparison surface; the archive
items router lets M10-B tests create real M04 rows through the public API.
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
from app.db.session import create_db_engine, create_session_factory
from app.modules.archive.items_api import router as items_router
from app.modules.comparison.api import router as comparison_router
from app.modules.identity.api import get_current_user
from app.modules.identity.schemas import CurrentUser
from app.modules.identity.sessions import CSRF_COOKIE, CSRF_HEADER
from app.modules.planning.api import router as planning_router
from app.modules.property.api import router as property_router
from app.shared.errors import register_exception_handlers
from tests._m02m03_support import _settings

EMAIL_SUFFIX = "@m10a-test.example.com"
CSRF_VALUE = "test-csrf-token"
PLAN_PREFIX = "m10-api-"


def new_user() -> CurrentUser:
    return CurrentUser(
        id=uuid.uuid4(),
        email=f"user-{uuid.uuid4()}{EMAIL_SUFFIX}",
        display_name="M10 Tester",
        role="user",
        created_at=datetime.now(timezone.utc),
    )


def provision_user(user: CurrentUser, *, password_hash: str | None = None) -> None:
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


def create_plan_with_properties(
    client: TestClient,
    *,
    name: str = "计划",
    properties: tuple[str, ...] = ("甲", "乙"),
) -> tuple[dict, list[dict]]:
    plan = client.post(
        "/api/v1/plans",
        json={"name": f"{PLAN_PREFIX}{name}-{uuid.uuid4().hex[:6]}"},
        headers=csrf_headers(),
        cookies=csrf_cookies(),
    )
    assert plan.status_code == 201, plan.text
    created = []
    for property_name in properties:
        row = client.post(
            f"/api/v1/plans/{plan.json()['id']}/properties",
            json={"name": property_name},
            headers=csrf_headers(),
            cookies=csrf_cookies(),
        )
        assert row.status_code == 201, row.text
        created.append(row.json())
    return plan.json(), created


def create_comparison(
    client: TestClient,
    plan_id: str,
    *,
    name: str = "方案",
    property_ids: list[str] | None = None,
) -> dict:
    body: dict = {"name": name}
    if property_ids is not None:
        body["property_ids"] = property_ids
    response = client.post(
        f"/api/v1/plans/{plan_id}/comparisons",
        json=body,
        headers=csrf_headers(),
        cookies=csrf_cookies(),
    )
    assert response.status_code == 201, response.text
    return response.json()


def create_item(
    client: TestClient,
    property_id: str,
    *,
    item_code: str | None = "rent_monthly",
    name: str = "租金",
    category: str = "费用",
    nature: str = "费用信息",
    value_type: str = "number",
    value_number: float | None = 4500,
    value_text: str | None = None,
    value_unit: str | None = "元/月",
    condition_label: str | None = None,
) -> dict:
    body = {
        "item_code": item_code,
        "name": name,
        "category": category,
        "nature": nature,
        "value_type": value_type,
        "value_number": value_number if value_type == "number" else None,
        "value_text": value_text if value_type == "text" else None,
        "value_unit": value_unit,
        "condition_label": condition_label,
    }
    response = client.post(
        f"/api/v1/properties/{property_id}/items",
        json=body,
        headers=csrf_headers(),
        cookies=csrf_cookies(),
    )
    assert response.status_code == 201, response.text
    return response.json()


def confirm_item(client: TestClient, item_id: str, version: int = 1) -> dict:
    response = client.post(
        f"/api/v1/items/{item_id}/confirm",
        json={"version": version},
        headers=csrf_headers(),
        cookies=csrf_cookies(),
    )
    assert response.status_code == 200, response.text
    return response.json()


def generate(
    client: TestClient,
    comparison_id: str,
    key: str,
):
    return client.post(
        f"/api/v1/comparisons/{comparison_id}/generate",
        headers={**csrf_headers(), "Idempotency-Key": key},
        cookies=csrf_cookies(),
    )


def create_requirement(client: TestClient, plan_id: str, body: dict) -> dict:
    response = client.post(
        f"/api/v1/plans/{plan_id}/requirements",
        json=body,
        headers=csrf_headers(),
        cookies=csrf_cookies(),
    )
    assert response.status_code == 201, response.text
    return response.json()


def build_app(tmp_path, user: CurrentUser) -> FastAPI:
    configure_logging()
    settings = _settings(tmp_path)
    application = FastAPI(title="RentMate-M10A-Test")
    application.state.settings = settings
    engine = create_db_engine(settings.database_url)
    application.state.engine = engine
    application.state.session_factory = create_session_factory(engine)
    register_exception_handlers(application)
    application.include_router(planning_router, prefix="/api/v1")
    application.include_router(property_router, prefix="/api/v1")
    application.include_router(items_router, prefix="/api/v1")
    application.include_router(comparison_router, prefix="/api/v1")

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
    """Remove every row created by M10 tests, in FK-safe order."""

    engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    pattern = f"{PLAN_PREFIX}%"
    try:
        with engine.begin() as db:
            db.execute(text("SET LOCAL rentmate.history_maintenance = 'on'"))
            plan_filter = (
                "SELECT cp.id FROM comparison_plans cp "
                "JOIN rental_plans rp ON rp.id = cp.plan_id "
                "WHERE rp.name LIKE :pattern"
            )
            result_filter = (
                "SELECT cr.id FROM comparison_results cr "
                "JOIN comparison_plans cp ON cp.id = cr.comparison_plan_id "
                "JOIN rental_plans rp ON rp.id = cp.plan_id "
                "WHERE rp.name LIKE :pattern"
            )
            property_filter = (
                "SELECT p.id FROM properties p "
                "JOIN rental_plans rp ON rp.id = p.plan_id "
                "WHERE rp.name LIKE :pattern"
            )
            item_filter = (
                "SELECT id FROM information_items "
                f"WHERE property_id IN ({property_filter})"
            )
            material_filter = (
                "SELECT id FROM materials WHERE plan_id IN "
                "(SELECT id FROM rental_plans WHERE name LIKE :pattern)"
            )
            db.execute(
                text(
                    "DELETE FROM comparison_summaries "
                    f"WHERE result_id IN ({result_filter})"
                ),
                {"pattern": pattern},
            )
            db.execute(
                text(f"DELETE FROM comparison_results WHERE comparison_plan_id IN ({plan_filter})"),
                {"pattern": pattern},
            )
            db.execute(
                text(f"DELETE FROM comparison_dimensions WHERE comparison_plan_id IN ({plan_filter})"),
                {"pattern": pattern},
            )
            db.execute(
                text(
                    "DELETE FROM comparison_plan_properties "
                    f"WHERE comparison_plan_id IN ({plan_filter})"
                ),
                {"pattern": pattern},
            )
            db.execute(
                text(f"DELETE FROM comparison_plans WHERE id IN ({plan_filter})"),
                {"pattern": pattern},
            )
            db.execute(
                text(
                    "DELETE FROM difference_record_assertions "
                    f"WHERE difference_id IN (SELECT id FROM difference_records "
                    f"WHERE item_id IN ({item_filter}))"
                ),
                {"pattern": pattern},
            )
            db.execute(
                text(
                    "DELETE FROM difference_records "
                    f"WHERE item_id IN ({item_filter})"
                ),
                {"pattern": pattern},
            )
            db.execute(
                text(f"DELETE FROM information_history WHERE item_id IN ({item_filter})"),
                {"pattern": pattern},
            )
            db.execute(
                text(f"DELETE FROM source_assertions WHERE item_id IN ({item_filter})"),
                {"pattern": pattern},
            )
            db.execute(
                text(f"DELETE FROM information_items WHERE property_id IN ({property_filter})"),
                {"pattern": pattern},
            )
            db.execute(
                text(
                    "DELETE FROM issue_logs WHERE issue_id IN "
                    f"(SELECT id FROM issues WHERE property_id IN ({property_filter}))"
                ),
                {"pattern": pattern},
            )
            db.execute(
                text(
                    "DELETE FROM issue_links WHERE issue_id IN "
                    f"(SELECT id FROM issues WHERE property_id IN ({property_filter}))"
                ),
                {"pattern": pattern},
            )
            db.execute(
                text(f"DELETE FROM issues WHERE property_id IN ({property_filter})"),
                {"pattern": pattern},
            )
            db.execute(
                text(
                    "DELETE FROM verification_items WHERE task_id IN "
                    "(SELECT id FROM verification_tasks "
                    f"WHERE property_id IN ({property_filter}))"
                ),
                {"pattern": pattern},
            )
            db.execute(
                text(
                    f"DELETE FROM verification_tasks WHERE property_id IN ({property_filter})"
                ),
                {"pattern": pattern},
            )
            db.execute(
                text(
                    "DELETE FROM material_links "
                    f"WHERE material_id IN ({material_filter}) "
                    f"OR (target_type = 'property' AND target_id IN ({property_filter}))"
                ),
                {"pattern": pattern},
            )
            db.execute(
                text(f"DELETE FROM materials WHERE id IN ({material_filter})"),
                {"pattern": pattern},
            )
            db.execute(
                text(
                    "DELETE FROM requirements WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE :pattern)"
                ),
                {"pattern": pattern},
            )
            db.execute(
                text(
                    "DELETE FROM properties WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE name LIKE :pattern)"
                ),
                {"pattern": pattern},
            )
            db.execute(
                text("DELETE FROM rental_plans WHERE name LIKE :pattern"),
                {"pattern": pattern},
            )
            db.execute(
                text("DELETE FROM users WHERE email LIKE :pattern"),
                {"pattern": f"%{EMAIL_SUFFIX}"},
            )
    finally:
        engine.dispose()


__all__ = [
    "CSRF_VALUE",
    "EMAIL_SUFFIX",
    "PLAN_PREFIX",
    "api_client",
    "build_app",
    "confirm_item",
    "create_comparison",
    "create_item",
    "create_plan_with_properties",
    "create_requirement",
    "csrf_cookies",
    "csrf_headers",
    "db_session",
    "generate",
    "new_user",
    "provision_user",
    "purge",
]
