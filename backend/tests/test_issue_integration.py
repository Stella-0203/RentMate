"""Permanent M03/M09/Viewing integration tests."""

import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.modules.archive.models import Material
from app.modules.issue import repo as issue_repo
from app.modules.property import service as property_service
from app.modules.property.models import Property
from app.modules.viewing.models import ViewingRecord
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


def _seed(client: TestClient, user, name: str = "m06m09-plan"):
    support.provision_user(user)
    plan = client.post(
        "/api/v1/plans",
        json={"name": name},
        headers=support.csrf_headers(),
        cookies=support.csrf_cookies(),
    )
    assert plan.status_code == 201, plan.text
    prop = client.post(
        f"/api/v1/plans/{plan.json()['id']}/properties",
        json={"name": f"{name}-房源"},
        headers=support.csrf_headers(),
        cookies=support.csrf_cookies(),
    )
    assert prop.status_code == 201, prop.text
    return plan.json()["id"], prop.json()["id"]


def _issue(client: TestClient, property_id: str, title: str = "问题") -> str:
    response = client.post(
        f"/api/v1/properties/{property_id}/issues",
        json={"title": title},
        headers=support.csrf_headers(),
        cookies=support.csrf_cookies(),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _patch(client: TestClient, issue_id: str, status: str):
    return client.patch(
        f"/api/v1/issues/{issue_id}",
        json={"status": status},
        headers=support.csrf_headers(),
        cookies=support.csrf_cookies(),
    )


def _count(client: TestClient, property_id: str) -> int:
    response = client.get(f"/api/v1/properties/{property_id}")
    assert response.status_code == 200, response.text
    return response.json()["open_issue_count"]


def _viewing(property_id: str) -> str:
    with support.db_session() as db:
        record = ViewingRecord(
            property_id=uuid.UUID(property_id),
            viewed_at=datetime.now(timezone.utc),
            checklist=[],
        )
        db.add(record)
        db.commit()
        return str(record.id)


def test_property_open_issue_count_transitions(tmp_path: Path):
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        _plan, property1 = _seed(client, user)
        _plan2, property2 = _seed(client, user, "m06m09-plan-2")
        issue1 = _issue(client, property1)
        assert _count(client, property1) == 1
        assert _count(client, property2) == 0

        assert _patch(client, issue1, "resolved").status_code == 200
        assert _count(client, property1) == 0
        assert _patch(client, issue1, "tracking").status_code == 200
        assert _count(client, property1) == 1
        assert _patch(client, issue1, "tracking").status_code == 200
        assert _count(client, property1) == 1
        assert _patch(client, issue1, "closed_unresolved").status_code == 200
        assert _count(client, property1) == 0

        issue2 = _issue(client, property2, "第二房源问题")
        assert _count(client, property1) == 0
        assert _count(client, property2) == 1

        with support.db_session() as db:
            prop1 = db.get(Property, uuid.UUID(property1))
            prop2 = db.get(Property, uuid.UUID(property2))
            assert property_service.derived_counts(db, prop1)[2] == issue_repo.count_open(
                db, uuid.UUID(property1)
            )
            assert property_service.derived_counts(db, prop2)[2] == 1
        assert issue2


def test_count_is_isolated_by_user_and_plan(tmp_path: Path):
    owner = support.new_user()
    other = support.new_user()
    with support.api_client(tmp_path, owner) as owner_client:
        _owner_plan, owner_property = _seed(owner_client, owner)
        owner_issue = _issue(owner_client, owner_property)
        assert _count(owner_client, owner_property) == 1

        with support.api_client(tmp_path, other) as other_client:
            _other_plan, other_property = _seed(
                other_client, other, "m06m09-plan-other"
            )
            _issue(other_client, other_property, "他人的问题")

        assert _count(owner_client, owner_property) == 1
        assert owner_client.get(f"/api/v1/properties/{other_property}").status_code == 404
        assert owner_client.get(f"/api/v1/issues/{owner_issue}").status_code == 200

        with support.db_session() as db:
            prop = db.get(Property, uuid.UUID(owner_property))
            other_prop = db.get(Property, uuid.UUID(other_property))
            assert property_service.derived_counts(db, prop)[2] == 1
            assert property_service.derived_counts(db, other_prop)[2] == 1


def test_viewing_record_link_validation(tmp_path: Path):
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        _plan, property1 = _seed(client, user)
        _plan2, property2 = _seed(client, user, "m06m09-plan-2")
        issue = _issue(client, property1)
        viewing1 = _viewing(property1)
        viewing2 = _viewing(property2)

        linked = client.post(
            f"/api/v1/issues/{issue}/links",
            json={"target_type": "viewing_record", "target_id": viewing1},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert linked.status_code == 201, linked.text
        detail = client.get(f"/api/v1/issues/{issue}")
        assert detail.status_code == 200
        assert len(detail.json()["links"]) == 1

        missing = client.post(
            f"/api/v1/issues/{issue}/links",
            json={"target_type": "viewing_record", "target_id": str(uuid.uuid4())},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert missing.status_code == 404

        cross = client.post(
            f"/api/v1/issues/{issue}/links",
            json={"target_type": "viewing_record", "target_id": viewing2},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert cross.status_code == 422
        assert cross.json()["code"] == "VALIDATION_FAILED"

        other = support.new_user()
        with support.api_client(tmp_path, other) as other_client:
            _other_plan, other_property = _seed(
                other_client, other, "m06m09-plan-other"
            )
            other_viewing = _viewing(other_property)
        foreign = client.post(
            f"/api/v1/issues/{issue}/links",
            json={"target_type": "viewing_record", "target_id": other_viewing},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert foreign.status_code == 404
        assert foreign.json()["code"] == "OVERREACH"


def test_unavailable_target_types_fail_closed(tmp_path: Path):
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        _plan, property_id = _seed(client, user)
        issue = _issue(client, property_id)
        for target_type in ("extracted_claim", "verification_item"):
            response = client.post(
                f"/api/v1/issues/{issue}/links",
                json={"target_type": target_type, "target_id": str(uuid.uuid4())},
                headers=support.csrf_headers(),
                cookies=support.csrf_cookies(),
            )
            assert response.status_code == 422, response.text
            assert response.json()["code"] == "VALIDATION_FAILED"
            assert response.json()["details"] == [
                {"field": "target_type", "issue": "not_supported"}
            ]

        # A supported target still works after the fail-closed guard.
        with support.db_session() as db:
            material = Material(
                plan_id=uuid.UUID(
                    client.get(f"/api/v1/properties/{property_id}")
                    .json()["plan_id"]
                ),
                title="依据材料",
                material_type="text",
                origin="other",
                content_text="text",
                parse_status="parsed",
                uploaded_by=user.id,
            )
            db.add(material)
            db.commit()
            material_id = str(material.id)
        supported = client.post(
            f"/api/v1/issues/{issue}/links",
            json={"target_type": "material", "target_id": material_id},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert supported.status_code == 201, supported.text
