"""M02 layer-3 API tests with fake users and CSRF token pairs."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests import _m02m03_support as support


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _create_plan(client: TestClient, user, **overrides):
    support.provision_user(user)
    body = {"name": "m02m03-plan", "city": "上海", "area": "徐汇", "note": None}
    body.update(overrides)
    return client.post(
        "/api/v1/plans",
        json=body,
        headers=support.csrf_headers(),
        cookies=support.csrf_cookies(),
    )


def test_create_plan_validation(tmp_path: Path):
    """TC3-PLAN-01: bad names give 422 with no DB write."""
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        for body in ({"name": ""}, {"name": "x" * 81}, {}):
            resp = client.post(
                "/api/v1/plans",
                json=body,
                headers=support.csrf_headers(),
                cookies=support.csrf_cookies(),
            )
            assert resp.status_code == 422
            assert resp.json()["code"] == "VALIDATION_FAILED"
        listing = client.get("/api/v1/plans")
        assert listing.json()["total"] == 0


def test_create_and_list_shape(tmp_path: Path):
    """TC3-PLAN-02: list envelope + derived counts from the DB."""
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        created = _create_plan(client, user)
        assert created.status_code == 201, created.text
        body = created.json()
        assert set(body) >= {
            "id", "name", "city", "area", "note", "is_demo",
            "requirement_count", "property_count", "created_at", "updated_at",
        }
        assert body["requirement_count"] == 0 and body["property_count"] == 0

        plan_id = body["id"]
        req = client.post(
            f"/api/v1/plans/{plan_id}/requirements",
            json={"name": "预算", "kind": "hard", "dimension": "租金", "value_number": 4500},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert req.status_code == 201, req.text
        assert req.json()["value_number"] == 4500.0

        listing = client.get("/api/v1/plans").json()
        assert listing["page"] == 1 and listing["size"] == 20
        assert listing["total"] == 1
        assert listing["items"][0]["requirement_count"] == 1  # only active

        # Shelving one requirement must NOT change requirement_count.
        patch = client.patch(
            f"/api/v1/requirements/{req.json()['id']}",
            json={"status": "shelved"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert patch.status_code == 200, patch.text
        assert client.get("/api/v1/plans").json()["items"][0]["requirement_count"] == 0


def test_shelved_to_active_is_409(tmp_path: Path):
    """TC3-REQ-01: shelving is one-way at the HTTP boundary."""
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        created = _create_plan(client, user).json()
        plan_id = created["id"]
        req = client.post(
            f"/api/v1/plans/{plan_id}/requirements",
            json={"name": "宠物", "kind": "hard", "dimension": "使用限制"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        ).json()
        rid = req["id"]
        shelve = client.patch(
            f"/api/v1/requirements/{rid}",
            json={"status": "shelved"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert shelve.status_code == 200
        again = client.patch(
            f"/api/v1/requirements/{rid}",
            json={"status": "active"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert again.status_code == 409
        assert again.json()["code"] == "STATE_ILLEGAL"


def test_cross_user_access_is_404_overreach(tmp_path: Path):
    """TC3-SEC-01: 404 OVERREACH, never 403, for someone else's plan."""
    owner = support.new_user()
    other = support.new_user()
    with support.api_client(tmp_path, owner) as owner_client:
        plan_id = _create_plan(owner_client, owner).json()["id"]

    with support.api_client(tmp_path, other) as other_client:
        for method, path in (
            ("get", f"/api/v1/plans/{plan_id}"),
            ("patch", f"/api/v1/plans/{plan_id}"),
            ("get", f"/api/v1/plans/{plan_id}/requirements"),
        ):
            kwargs = {"headers": support.csrf_headers(), "cookies": support.csrf_cookies()} if method == "patch" else {}
            if method == "patch":
                kwargs["json"] = {"name": "偷改"}
            resp = getattr(other_client, method)(path, **kwargs)
            assert resp.status_code == 404, (method, path, resp.text)
            assert resp.json()["code"] == "OVERREACH"
