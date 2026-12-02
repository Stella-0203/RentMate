"""M06 layer-3 API tests (COMM-01..04) with fake users and CSRF pairs."""

import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.modules.agent.models import AgentJob
from tests import _m06_support as support


@pytest.fixture(scope="module", autouse=True)
def _tables():
    support.verify_m06_tables()
    yield


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _seed_context(client: TestClient, user, plan_name: str = "m06m09-plan"):
    support.provision_user(user)
    plan = client.post(
        "/api/v1/plans",
        json={"name": plan_name},
        headers=support.csrf_headers(),
        cookies=support.csrf_cookies(),
    )
    assert plan.status_code == 201, plan.text
    prop = client.post(
        f"/api/v1/plans/{plan.json()['id']}/properties",
        json={"name": f"{plan_name}-房源"},
        headers=support.csrf_headers(),
        cookies=support.csrf_cookies(),
    )
    assert prop.status_code == 201, prop.text
    return plan.json()["id"], prop.json()["id"]


def _seed(client: TestClient, user, plan_name: str = "m06m09-plan"):
    return _seed_context(client, user, plan_name)[1]


def _upload_text(client: TestClient, property_id: str, text: str = "材料") -> str:
    response = client.post(
        f"/api/v1/properties/{property_id}/materials",
        json={"content_text": text},
        headers=support.csrf_headers(),
        cookies=support.csrf_cookies(),
    )
    assert response.status_code == 202, response.text
    return response.json()["material"]["id"]


def _create_communication(client: TestClient, property_id: str, **overrides):
    body = {"occurred_at": "2026-11-29T10:00:00+00:00", "content": "沟通"}
    body.update(overrides)
    return client.post(
        f"/api/v1/properties/{property_id}/communications",
        json=body,
        headers=support.csrf_headers(),
        cookies=support.csrf_cookies(),
    )


def test_create_list_detail_append(tmp_path: Path):
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        property_id = _seed(client, user)
        created = client.post(
            f"/api/v1/properties/{property_id}/communications",
            json={
                "occurred_at": "2026-11-29T10:00:00+00:00",
                "counterparty": "房东",
                "channel": "wechat",
                "content": "租金4500",
            },
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert created.status_code == 201, created.text
        body = created.json()
        assert body["current_version"]["version_no"] == 1
        assert len(body["versions"]) == 1
        assert body["attachments"] == []

        listing = client.get(f"/api/v1/properties/{property_id}/communications")
        assert listing.status_code == 200
        assert listing.json()["total"] == 1

        detail = client.get(f"/api/v1/communications/{body['id']}")
        assert detail.status_code == 200
        assert detail.json()["counterparty"] == "房东"

        appended = client.post(
            f"/api/v1/communications/{body['id']}/versions",
            json={"content": "新版本"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert appended.status_code == 201, appended.text
        assert appended.json()["version_no"] == 2

        detail2 = client.get(f"/api/v1/communications/{body['id']}").json()
        assert [v["version_no"] for v in detail2["versions"]] == [1, 2]
        assert detail2["current_version"]["content"] == "新版本"


def test_csrf_and_validation(tmp_path: Path):
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        property_id = _seed(client, user)
        missing_csrf = client.post(
            f"/api/v1/properties/{property_id}/communications",
            json={"occurred_at": "2026-11-29T10:00:00+00:00", "content": "x"},
        )
        assert missing_csrf.status_code == 403
        assert missing_csrf.json()["code"] == "CSRF_INVALID"

        bad = client.post(
            f"/api/v1/properties/{property_id}/communications",
            json={"occurred_at": "2026-11-29T10:00:00+00:00", "content": ""},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert bad.status_code == 422
        assert bad.json()["code"] == "VALIDATION_FAILED"

