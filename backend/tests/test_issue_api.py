"""M09 layer-3 API tests (ISSUE-01..06) with fake users and CSRF pairs."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.archive.models import Material
from tests import _m09_support as support


@pytest.fixture(scope="module", autouse=True)
def _tables():
    support.verify_m09_tables()
    yield


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _seed(client: TestClient, user):
    support.provision_user(user)
    plan = client.post(
        "/api/v1/plans",
        json={"name": "m06m09-plan"},
        headers=support.csrf_headers(),
        cookies=support.csrf_cookies(),
    )
    assert plan.status_code == 201, plan.text
    prop = client.post(
        f"/api/v1/plans/{plan.json()['id']}/properties",
        json={"name": "m06m09-房源"},
        headers=support.csrf_headers(),
        cookies=support.csrf_cookies(),
    )
    assert prop.status_code == 201, prop.text
    return prop.json()["id"]


def test_issue_list_status_filter_and_tracking_first(tmp_path: Path):
    """ISSUE-01 (M09 spec §4): status filter + 未处理优先默认排序."""
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        property_id = _seed(client, user)
        h = support.csrf_headers()
        c = support.csrf_cookies()
        for title in ("第一条", "第二条"):
            r = client.post(
                f"/api/v1/properties/{property_id}/issues",
                json={"title": title},
                headers=h,
                cookies=c,
            )
            assert r.status_code == 201, r.text

        # Make the newest issue resolved; default list must still put the
        # remaining tracking one first.
        resolved = client.post(
            f"/api/v1/properties/{property_id}/issues",
            json={"title": "已解决"},
            headers=h,
            cookies=c,
        ).json()
        client.patch(
            f"/api/v1/issues/{resolved['id']}",
            json={"status": "resolved"},
            headers=h,
            cookies=c,
        )

        all_rows = client.get(f"/api/v1/properties/{property_id}/issues").json()
        assert [i["status"] for i in all_rows["items"]][:2] == ["tracking", "tracking"]

        resolved_only = client.get(
            f"/api/v1/properties/{property_id}/issues", params={"status": "resolved"}
        ).json()
        assert resolved_only["total"] == 1
        assert resolved_only["items"][0]["id"] == resolved["id"]

        bad = client.get(
            f"/api/v1/properties/{property_id}/issues", params={"status": "not-a-status"}
        )
        assert bad.status_code == 422


def test_issue_writes_commit_failure_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        property_id = _seed(client, user)
        headers = support.csrf_headers()
        cookies = support.csrf_cookies()
        original = Session.commit
        armed = {"on": False}

        def commit(self: Session) -> None:
            if armed["on"]:
                raise RuntimeError("db commit failed")
            original(self)

        monkeypatch.setattr(Session, "commit", commit)
        armed["on"] = True
        with pytest.raises(RuntimeError, match="db commit failed"):
            client.post(
                f"/api/v1/properties/{property_id}/issues",
                json={"title": "不应落库"},
                headers=headers,
                cookies=cookies,
            )
        armed["on"] = False
        assert client.get(f"/api/v1/properties/{property_id}/issues").json()["total"] == 0

        created = client.post(
            f"/api/v1/properties/{property_id}/issues",
            json={"title": "保留问题"},
            headers=headers,
            cookies=cookies,
        )
        assert created.status_code == 201
        issue_id = created.json()["id"]

        armed["on"] = True
        with pytest.raises(RuntimeError, match="db commit failed"):
            client.patch(
                f"/api/v1/issues/{issue_id}",
                json={"status": "resolved"},
                headers=headers,
                cookies=cookies,
            )
        armed["on"] = False
        assert client.get(f"/api/v1/issues/{issue_id}").json()["status"] == "tracking"

        armed["on"] = True
        with pytest.raises(RuntimeError, match="db commit failed"):
            client.post(
                f"/api/v1/issues/{issue_id}/logs",
                json={"content": "不应写入"},
                headers=headers,
                cookies=cookies,
            )
        armed["on"] = False
        assert client.get(f"/api/v1/issues/{issue_id}").json()["logs"] == []

        with support.db_session() as session:
            plan_id = session.execute(
                text("SELECT plan_id FROM properties WHERE id=:pid"),
                {"pid": property_id},
            ).scalar_one()
            material = Material(
                plan_id=plan_id,
                title="m09-link.txt",
                material_type="text",
                origin="other",
                content_text="链接目标",
                parse_status="parsed",
                uploaded_by=user.id,
            )
            session.add(material)
            session.flush()
            material_id = str(material.id)
            session.commit()

        armed["on"] = True
        with pytest.raises(RuntimeError, match="db commit failed"):
            client.post(
                f"/api/v1/issues/{issue_id}/links",
                json={"target_type": "material", "target_id": material_id},
                headers=headers,
                cookies=cookies,
            )
        armed["on"] = False
        assert client.get(f"/api/v1/issues/{issue_id}").json()["links"] == []


def test_issue_lifecycle(tmp_path: Path):
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        property_id = _seed(client, user)
        created = client.post(
            f"/api/v1/properties/{property_id}/issues",
            json={"title": "水费争议", "description": "待确认"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert created.status_code == 201, created.text
        issue = created.json()
        assert issue["status"] == "tracking"
        assert issue["links"] == [] and issue["logs"] == []

        listing = client.get(f"/api/v1/properties/{property_id}/issues")
        assert listing.status_code == 200
        assert listing.json()["total"] == 1

        log = client.post(
            f"/api/v1/issues/{issue['id']}/logs",
            json={"content": "联系了房东"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert log.status_code == 201, log.text

        patch = client.patch(
            f"/api/v1/issues/{issue['id']}",
            json={"status": "resolved"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert patch.status_code == 200, patch.text
        detail = patch.json()
        assert detail["status"] == "resolved"
        # status change writes a log too
        assert len(detail["logs"]) == 2

        illegal = client.patch(
            f"/api/v1/issues/{issue['id']}",
            json={"status": "closed_unresolved"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert illegal.status_code == 409
        assert illegal.json()["code"] == "STATE_ILLEGAL"


def test_csrf_and_validation(tmp_path: Path):
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        property_id = _seed(client, user)
        missing = client.post(
            f"/api/v1/properties/{property_id}/issues",
            json={"title": "x"},
        )
        assert missing.status_code == 403
        assert missing.json()["code"] == "CSRF_INVALID"

        bad = client.post(
            f"/api/v1/properties/{property_id}/issues",
            json={"title": ""},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert bad.status_code == 422
