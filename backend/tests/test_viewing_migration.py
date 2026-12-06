"""M05 production-schema integration: real tables, API, and FK/index checks."""

from __future__ import annotations

import os
import uuid
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text

from app.core.settings import Settings
from app.main import create_app


def _settings(tmp_path: Path) -> Settings:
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


def _csrf(client: TestClient) -> dict[str, str]:
    token = client.cookies.get("csrf_token")
    assert token
    return {"x-csrf-token": token}


def test_viewing_migration_exposes_real_schema() -> None:
    engine = create_engine(os.environ["DATABASE_URL"])
    try:
        inspector = inspect(engine)
        assert {"viewing_records", "viewing_observations"} <= set(inspector.get_table_names())
        record_columns = {column["name"] for column in inspector.get_columns("viewing_records")}
        assert {
            "id",
            "property_id",
            "viewed_at",
            "remark",
            "checklist",
            "checklist_generated_at",
            "created_at",
            "updated_at",
        } <= record_columns
        observation_columns = {
            column["name"] for column in inspector.get_columns("viewing_observations")
        }
        assert {"id", "viewing_record_id", "content", "observed_at", "created_at"} <= observation_columns

        record_fks = inspector.get_foreign_keys("viewing_records")
        assert any(
            fk["referred_table"] == "properties" and fk["options"].get("ondelete") == "RESTRICT"
            for fk in record_fks
        )
        observation_fks = inspector.get_foreign_keys("viewing_observations")
        assert any(
            fk["referred_table"] == "viewing_records"
            and fk["options"].get("ondelete") == "CASCADE"
            for fk in observation_fks
        )
        assert any(
            index["name"] == "ix_viewing_records_property_id_viewed_at"
            for index in inspector.get_indexes("viewing_records")
        )
        assert any(
            index["name"] == "ix_viewing_observations_viewing_record_id_observed_at"
            for index in inspector.get_indexes("viewing_observations")
        )
        constraints = {c["name"] for c in inspector.get_check_constraints("viewing_records")}
        assert "ck_viewing_records_checklist" in constraints
    finally:
        engine.dispose()


def test_viewing_api_works_on_migrated_public_schema(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path)), headers={"Origin": "http://testserver"}) as client:
        email = f"m05-migration-{uuid.uuid4().hex}@example.com"
        registered = client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": "E2ePass123!", "display_name": "M05 Migration"},
        )
        assert registered.status_code == 200, registered.text

        plan = client.post(
            "/api/v1/plans",
            json={"name": "m05-migration-plan", "city": "上海", "area": "徐汇"},
            headers=_csrf(client),
        )
        assert plan.status_code == 201, plan.text
        plan_id = plan.json()["id"]

        prop = client.post(
            f"/api/v1/plans/{plan_id}/properties",
            json={"name": "M05 migration property"},
            headers=_csrf(client),
        )
        assert prop.status_code == 201, prop.text
        property_id = prop.json()["id"]

        created = client.post(
            f"/api/v1/properties/{property_id}/viewings",
            json={"viewed_at": "2026-12-01T10:00:00+08:00", "remark": "首次看房"},
            headers=_csrf(client),
        )
        assert created.status_code == 201, created.text
        viewing = created.json()
        viewing_id = viewing["id"]

        checklist_item = {
            "id": str(uuid.uuid4()),
            "text": "采光",
            "source_type": "requirement",
            "source_ref": None,
            "checked": False,
            "note": None,
            "order": 0,
        }
        updated = client.patch(
            f"/api/v1/viewings/{viewing_id}",
            json={"remark": "复看", "checklist": [checklist_item]},
            headers=_csrf(client),
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["remark"] == "复看"
        assert updated.json()["checklist"] == [checklist_item]

        observation = client.post(
            f"/api/v1/viewings/{viewing_id}/observations",
            json={"content": "现场采光良好"},
            headers=_csrf(client),
        )
        assert observation.status_code == 201, observation.text

        detail = client.get(f"/api/v1/viewings/{viewing_id}")
        assert detail.status_code == 200, detail.text
        body = detail.json()
        assert len(body["checklist"]) == 1
        assert body["checklist"][0]["text"] == "采光"
        assert len(body["observations"]) == 1
        assert body["observations"][0]["content"] == "现场采光良好"

        listing = client.get(f"/api/v1/properties/{property_id}/viewings")
        assert listing.status_code == 200, listing.text
        assert len(listing.json()["items"]) == 1

        client.cookies.clear()
        other = client.post(
            "/api/v1/auth/register",
            json={
                "email": f"m05-migration-other-{uuid.uuid4().hex}@example.com",
                "password": "E2ePass123!",
                "display_name": "M05 Other",
            },
        )
        assert other.status_code == 200, other.text
        other_id = other.json()["id"]
        assert client.get(f"/api/v1/viewings/{viewing_id}").status_code == 404
        assert client.get(f"/api/v1/properties/{property_id}/viewings").status_code == 404

    cleanup = create_engine(os.environ["DATABASE_URL"])
    try:
        with cleanup.begin() as conn:
            conn.execute(
                text(
                    "DELETE FROM viewing_observations "
                    "WHERE viewing_record_id IN ("
                    "SELECT id FROM viewing_records WHERE property_id=:pid)"
                ),
                {"pid": property_id},
            )
            conn.execute(text("DELETE FROM viewing_records WHERE property_id=:pid"), {"pid": property_id})
            conn.execute(text("DELETE FROM properties WHERE id=:pid"), {"pid": property_id})
            conn.execute(text("DELETE FROM rental_plans WHERE id=:plan_id"), {"plan_id": plan_id})
            conn.execute(text("DELETE FROM user_sessions WHERE user_id=:uid"), {"uid": registered.json()["id"]})
            conn.execute(text("DELETE FROM users WHERE id=:uid"), {"uid": registered.json()["id"]})
            conn.execute(text("DELETE FROM user_sessions WHERE user_id=:uid"), {"uid": other_id})
            conn.execute(text("DELETE FROM users WHERE id=:uid"), {"uid": other_id})
    finally:
        cleanup.dispose()
