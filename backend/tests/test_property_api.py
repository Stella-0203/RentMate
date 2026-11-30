"""M03 layer-3 API tests with fake users and CSRF token pairs."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.modules.planning.schemas import PlanCreate
from app.modules.planning.service import create_plan
from tests import _m02m03_support as support


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _plan_id(tmp_path: Path, user) -> str:
    """Create a plan directly in the DB and return its id."""
    with support.db_session() as db:
        support.provision_user(user)
        row = create_plan(
            db, user.id, PlanCreate(name="m02m03-plan", city=None, area=None, note=None)
        )
        db.commit()
        return str(row.id)


def _post_property(client: TestClient, plan_id: str, body: dict):
    return client.post(
        f"/api/v1/plans/{plan_id}/properties",
        json=body,
        headers=support.csrf_headers(),
        cookies=support.csrf_cookies(),
    )


def test_lightweight_create(tmp_path: Path):
    """TC3-PROP-01: name-only create; DTO has no timestamps; counts start 0."""
    user = support.new_user()
    plan_id = _plan_id(tmp_path, user)
    with support.api_client(tmp_path, user) as client:
        first = _post_property(client, plan_id, {"name": "m02m03-light"})
        assert first.status_code == 201, first.text
        body = first.json()
        assert "created_at" not in body and "updated_at" not in body
        assert body["status"] == "to_learn"
        assert body["material_count"] == 0
        assert body["pending_item_count"] == 0
        assert body["open_issue_count"] == 0

        second = _post_property(
            client, plan_id,
            {
                "name": "m02m03-full",
                "source_channel": "中介微信",
                "source_url": "https://example.com/1",
                "note": "备注",
                "status": "signed",  # not in PropertyCreate: ignored by Pydantic
            },
        )
        assert second.status_code == 201, second.text
        assert second.json()["status"] == "to_learn"


def test_four_state_changes(tmp_path: Path):
    """TC3-PROP-02: four states are mutually convertible; invalid gives 422."""
    user = support.new_user()
    plan_id = _plan_id(tmp_path, user)
    with support.api_client(tmp_path, user) as client:
        pid = _post_property(client, plan_id, {"name": "m02m03-state"}).json()["id"]
        for status in ("signed", "considering", "abandoned"):
            resp = client.patch(
                f"/api/v1/properties/{pid}",
                json={"status": status},
                headers=support.csrf_headers(),
                cookies=support.csrf_cookies(),
            )
            assert resp.status_code == 200, resp.text
            assert resp.json()["status"] == status
        bad = client.patch(
            f"/api/v1/properties/{pid}",
            json={"status": "rented"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert bad.status_code == 422
        assert bad.json()["code"] == "VALIDATION_FAILED"


def test_overview_counts(tmp_path: Path):
    """PROP-05: sections and badges are real DB aggregates."""
    user = support.new_user()
    plan_id = _plan_id(tmp_path, user)
    with support.api_client(tmp_path, user) as client:
        pid = _post_property(client, plan_id, {"name": "m02m03-overview"}).json()["id"]
    with support.db_session() as db:
        for status in ("pending", "pending", "pending", "excluded"):
            db.execute(
                text(
                    """
                    INSERT INTO information_items
                      (property_id, name, category, nature, confirm_status, status_before_exclusion)
                    VALUES (:pid, :name, 'fact', 'assertion', :status, :prior)
                    """
                ),
                {"pid": pid, "name": f"m02m03-item-{status}", "status": status,
                 "prior": "pending" if status == "excluded" else None},
            )
        db.commit()
    with support.api_client(tmp_path, user) as client:
        resp = client.get(f"/api/v1/properties/{pid}/overview")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["sections"] == {
            "pending": 3, "confirmed": 0, "recheck": 0, "excluded": 1
        }
        assert body["badges"]["recheck"] == 0


def test_cross_user_property_access_is_404(tmp_path: Path):
    """TC3-SEC-04: 404 OVERREACH for someone else's property."""
    owner = support.new_user()
    other = support.new_user()
    plan_id = _plan_id(tmp_path, owner)
    with support.api_client(tmp_path, owner) as owner_client:
        pid = _post_property(owner_client, plan_id, {"name": "m02m03-secret"}).json()["id"]

    with support.api_client(tmp_path, other) as other_client:
        for method, path in (
            ("get", f"/api/v1/properties/{pid}"),
            ("get", f"/api/v1/properties/{pid}/overview"),
        ):
            resp = getattr(other_client, method)(path)
            assert resp.status_code == 404
            assert resp.json()["code"] == "OVERREACH"

        patch = other_client.patch(
            f"/api/v1/properties/{pid}",
            json={"status": "signed"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert patch.status_code == 404
        assert patch.json()["code"] == "OVERREACH"
