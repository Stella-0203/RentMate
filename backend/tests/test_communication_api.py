"""M06 layer-3 API tests (COMM-01..04) with fake users and CSRF pairs."""

import uuid
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.modules.agent.models import AgentJob
from app.modules.communication.schemas import VersionDTO
from tests import _m06_support as support

REPO_ROOT = Path(__file__).resolve().parents[2]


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
        # COMM-04 answers with the new version object, never the full record.
        appended_body = appended.json()
        assert set(appended_body) == {"id", "version_no", "content", "created_at"}
        assert appended_body["version_no"] == 2
        assert appended_body["content"] == "新版本"

        detail2 = client.get(f"/api/v1/communications/{body['id']}").json()
        assert [v["version_no"] for v in detail2["versions"]] == [1, 2]
        assert detail2["current_version"]["content"] == "新版本"
        assert appended_body == detail2["current_version"]
        # The detail read keeps returning the full Communication record.
        assert {"id", "property_id", "occurred_at", "current_version", "versions", "attachments"} <= set(detail2)


def test_create_and_append_commit_failure_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        property_id = _seed(client, user)
        original = Session.commit
        armed = {"on": False}

        def commit(self: Session) -> None:
            if armed["on"]:
                raise RuntimeError("db commit failed")
            original(self)

        monkeypatch.setattr(Session, "commit", commit)
        armed["on"] = True
        with pytest.raises(RuntimeError, match="db commit failed"):
            _create_communication(client, property_id)
        armed["on"] = False
        listing = client.get(f"/api/v1/properties/{property_id}/communications")
        assert listing.status_code == 200
        assert listing.json()["total"] == 0

        created = _create_communication(client, property_id)
        assert created.status_code == 201, created.text
        record_id = created.json()["id"]
        armed["on"] = True
        with pytest.raises(RuntimeError, match="db commit failed"):
            client.post(
                f"/api/v1/communications/{record_id}/versions",
                json={"content": "新版本"},
                headers=support.csrf_headers(),
                cookies=support.csrf_cookies(),
            )
        armed["on"] = False
        detail = client.get(f"/api/v1/communications/{record_id}")
        assert detail.status_code == 200
        assert [row["version_no"] for row in detail.json()["versions"]] == [1]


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


def test_append_version_contract_is_the_version_object(tmp_path: Path):
    """COMM-04: the live response, the generated OpenAPI, and the contract agree."""
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        property_id = _seed(client, user)
        created = _create_communication(client, property_id)
        assert created.status_code == 201, created.text
        cid = created.json()["id"]
        appended = client.post(
            f"/api/v1/communications/{cid}/versions",
            json={"content": "第二版"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert appended.status_code == 201, appended.text
        detail = client.get(f"/api/v1/communications/{cid}")
        assert detail.status_code == 200
        generated = client.get("/openapi.json").json()

    # The response is the created version, not the Communication record.
    expected = {"id", "version_no", "content", "created_at"}
    assert set(VersionDTO.model_fields) == expected
    assert set(appended.json()) == expected
    assert appended.json() == detail.json()["current_version"]
    assert "property_id" not in appended.json() and "versions" not in appended.json()

    def json_schema(spec: dict, path: str, method: str, status: str) -> dict:
        return spec["paths"][path][method]["responses"][status]["content"]["application/json"]["schema"]

    # The application's own OpenAPI points the 201 at VersionDTO.
    live_schema = json_schema(generated, "/api/v1/communications/{cid}/versions", "post", "201")
    assert live_schema["$ref"].endswith("/VersionDTO")
    live_version = generated["components"]["schemas"]["VersionDTO"]

    # The hand-written contract points it at CommunicationVersion, with the same fields.
    written = yaml.safe_load((REPO_ROOT / "API_OPENAPI_V1.yaml").read_text("utf-8"))
    assert json_schema(written, "/communications/{cid}/versions", "post", "201")["$ref"] == (
        "#/components/schemas/CommunicationVersion"
    )
    written_version = written["components"]["schemas"]["CommunicationVersion"]
    assert set(written_version["required"]) == expected == set(written_version["properties"])
    for field, declared in live_version["properties"].items():
        assert written_version["properties"][field]["type"] == declared["type"]
        assert written_version["properties"][field].get("format") == declared.get("format")
    assert written_version["properties"]["version_no"]["minimum"] == live_version["properties"]["version_no"]["minimum"]

    # Detail and create are untouched: both still answer with the full Communication record.
    assert json_schema(written, "/communications/{cid}", "get", "200")["$ref"] == "#/components/schemas/Communication"
    assert json_schema(written, "/properties/{pid}/communications", "post", "201")["$ref"] == (
        "#/components/schemas/Communication"
    )
    assert json_schema(generated, "/api/v1/communications/{cid}", "get", "200")["$ref"].endswith("/CommunicationDTO")
    assert json_schema(generated, "/api/v1/properties/{pid}/communications", "post", "201")["$ref"].endswith(
        "/CommunicationDTO"
    )
    record = written["components"]["schemas"]["Communication"]
    assert set(record["required"]) == {"id", "property_id", "occurred_at", "current_version"}
    assert set(record["properties"]["current_version"]["required"]) == expected
    assert set(record["properties"]["versions"]["items"]["properties"]) == expected

