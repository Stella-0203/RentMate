"""M06/M04 communication links and attachment integration tests."""

import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app.modules.agent.models import AgentJob
from tests import _m06_support as support
from tests.test_communication_api import (
    _create_communication,
    _seed_context,
    _upload_text,
)


@pytest.fixture(scope="module", autouse=True)
def _tables():
    support.verify_m06_tables()
    yield


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def test_attachment_lifecycle_and_m04_communication_link(tmp_path: Path):
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        plan_id, property_id = _seed_context(client, user)
        first_material = _upload_text(client, property_id, "第一份材料")
        created = _create_communication(
            client,
            property_id,
            attachment_material_ids=[first_material],
        )
        assert created.status_code == 201, created.text
        cid = created.json()["id"]
        assert [item["id"] for item in created.json()["attachments"]] == [first_material]

        second_material = _upload_text(client, property_id, "第二份材料")
        linked = client.post(
            f"/api/v1/materials/{second_material}/links",
            json={"target_type": "communication", "target_id": cid},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert linked.status_code == 201, linked.text
        detail = client.get(f"/api/v1/communications/{cid}").json()
        assert {item["id"] for item in detail["attachments"]} == {
            first_material,
            second_material,
        }

        duplicate = client.post(
            f"/api/v1/materials/{second_material}/links",
            json={"target_type": "communication", "target_id": cid},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["code"] == "STATE_ILLEGAL"

        removed = client.delete(
            f"/api/v1/materials/{second_material}/links/communication/{cid}",
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert removed.status_code == 204
        detail = client.get(f"/api/v1/communications/{cid}").json()
        assert [item["id"] for item in detail["attachments"]] == [first_material]

        # property target remains supported and uses the same 201 contract.
        secondary_property = client.post(
            f"/api/v1/plans/{plan_id}/properties",
            json={"name": "m06m09-second-property"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert secondary_property.status_code == 201, secondary_property.text
        property_link = client.post(
            f"/api/v1/materials/{first_material}/links",
            json={"target_type": "property", "target_id": secondary_property.json()["id"]},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert property_link.status_code == 201, property_link.text


def test_cross_plan_and_duplicate_attachments(tmp_path: Path):
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        _plan1, property1 = _seed_context(client, user, "m06m09-plan")
        _plan2, property2 = _seed_context(client, user, "m06m09-plan-2")
        material1 = _upload_text(client, property1, "同计划")
        material2 = _upload_text(client, property2, "跨计划")

        cross = _create_communication(
            client,
            property1,
            attachment_material_ids=[material2],
        )
        assert cross.status_code == 422, cross.text
        assert cross.json()["code"] == "VALIDATION_FAILED"

        duplicate = _create_communication(
            client,
            property1,
            attachment_material_ids=[material1, material1],
        )
        assert duplicate.status_code == 409, duplicate.text
        assert duplicate.json()["code"] == "STATE_ILLEGAL"

        listing = client.get(f"/api/v1/properties/{property1}/communications")
        assert listing.status_code == 200
        assert listing.json()["total"] == 0


def test_foreign_attachment_material_is_overreach(tmp_path: Path):
    owner = support.new_user()
    other = support.new_user()
    with support.api_client(tmp_path, owner) as owner_client:
        _owner_plan, owner_property = _seed_context(owner_client, owner)
        with support.api_client(tmp_path, other) as other_client:
            _other_plan, other_property = _seed_context(other_client, other, "m06m09-plan-other")
            other_material = _upload_text(other_client, other_property, "他人材料")
            created = _create_communication(
                other_client, other_property, attachment_material_ids=[other_material]
            )
            assert created.status_code == 201, created.text
            foreign = _create_communication(
                owner_client, owner_property, attachment_material_ids=[other_material]
            )
            assert foreign.status_code == 404, foreign.text
            assert foreign.json()["code"] == "OVERREACH"
            # Nothing was attached and the owner's communication list is empty.
            assert owner_client.get(
                f"/api/v1/properties/{owner_property}/communications"
            ).json()["total"] == 0


def test_cross_user_and_missing_record_are_overreach(tmp_path: Path):
    owner = support.new_user()
    other = support.new_user()
    with support.api_client(tmp_path, owner) as owner_client:
        _owner_plan, owner_property = _seed_context(owner_client, owner)
        owner_record = _create_communication(owner_client, owner_property)
        assert owner_record.status_code == 201, owner_record.text
        owner_cid = owner_record.json()["id"]

        with support.api_client(tmp_path, other) as other_client:
            _other_plan, other_property = _seed_context(
                other_client, other, "m06m09-plan-other"
            )
            other_record = _create_communication(other_client, other_property)
            assert other_record.status_code == 201, other_record.text
            other_cid = other_record.json()["id"]

        assert owner_client.get(f"/api/v1/communications/{other_cid}").status_code == 404
        append_other = owner_client.post(
            f"/api/v1/communications/{other_cid}/versions",
            json={"content": "越权"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert append_other.status_code == 404
        assert owner_client.get(f"/api/v1/communications/{uuid.uuid4()}").status_code == 404
        append_missing = owner_client.post(
            f"/api/v1/communications/{uuid.uuid4()}/versions",
            json={"content": "不存在"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert append_missing.status_code == 404
        assert owner_client.get(f"/api/v1/communications/{owner_cid}").status_code == 200


def test_material_link_target_errors_and_tombstone(tmp_path: Path):
    owner = support.new_user()
    other = support.new_user()
    with support.api_client(tmp_path, owner) as client:
        _plan1, property1 = _seed_context(client, owner, "m06m09-plan")
        _plan2, property2 = _seed_context(client, owner, "m06m09-plan-2")
        material = _upload_text(client, property1, "链接材料")
        record = _create_communication(client, property1)
        assert record.status_code == 201, record.text
        cid = record.json()["id"]

        missing = client.post(
            f"/api/v1/materials/{material}/links",
            json={"target_type": "communication", "target_id": str(uuid.uuid4())},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert missing.status_code == 404
        assert missing.json()["code"] == "OVERREACH"

        cross_record = _create_communication(client, property2)
        assert cross_record.status_code == 201, cross_record.text
        cross = client.post(
            f"/api/v1/materials/{material}/links",
            json={"target_type": "communication", "target_id": cross_record.json()["id"]},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert cross.status_code == 404
        assert cross.json()["code"] == "OVERREACH"

        with support.api_client(tmp_path, other) as other_client:
            _other_plan, other_property = _seed_context(
                other_client, other, "m06m09-plan-other"
            )
            other_record = _create_communication(other_client, other_property)
            assert other_record.status_code == 201, other_record.text
            foreign_material = _upload_text(other_client, other_property, "他人材料")
            other_cid = other_record.json()["id"]
        other_target = client.post(
            f"/api/v1/materials/{material}/links",
            json={"target_type": "communication", "target_id": other_cid},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert other_target.status_code == 404
        assert other_target.json()["code"] == "OVERREACH"
        foreign_material_link = client.post(
            f"/api/v1/materials/{foreign_material}/links",
            json={"target_type": "communication", "target_id": cid},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert foreign_material_link.status_code == 404
        assert foreign_material_link.json()["code"] == "OVERREACH"

        tombstoned = _upload_text(client, property1, "待删除材料")
        deleted = client.delete(
            f"/api/v1/materials/{tombstoned}",
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert deleted.status_code == 204
        tombstone_link = client.post(
            f"/api/v1/materials/{tombstoned}/links",
            json={"target_type": "communication", "target_id": cid},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert tombstone_link.status_code == 404
        assert tombstone_link.json()["code"] == "OVERREACH"

        linked = client.post(
            f"/api/v1/materials/{material}/links",
            json={"target_type": "communication", "target_id": cid},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert linked.status_code == 201
        duplicate = client.post(
            f"/api/v1/materials/{material}/links",
            json={"target_type": "communication", "target_id": cid},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert duplicate.status_code == 409
        removed = client.delete(
            f"/api/v1/materials/{material}/links/communication/{cid}",
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert removed.status_code == 204


def test_pagination_csrf_and_extract_commitments_enqueue(tmp_path: Path):
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        _plan, property_id = _seed_context(client, user)
        created = _create_communication(client, property_id)
        assert created.status_code == 201, created.text
        cid = created.json()["id"]
        v1 = created.json()["current_version"]["id"]

        appended = client.post(
            f"/api/v1/communications/{cid}/versions",
            json={"content": "第二版"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert appended.status_code == 201, appended.text
        v2 = appended.json()["id"]

        for query in ("page=0", "size=101", "page=abc"):
            bad = client.get(f"/api/v1/properties/{property_id}/communications?{query}")
            assert bad.status_code == 422, (query, bad.text)

        no_csrf_create = client.post(
            f"/api/v1/properties/{property_id}/communications",
            json={"occurred_at": "2026-11-29T10:00:00+00:00", "content": "x"},
        )
        assert no_csrf_create.status_code == 403
        no_csrf_append = client.post(
            f"/api/v1/communications/{cid}/versions",
            json={"content": "x"},
        )
        assert no_csrf_append.status_code == 403

        with support.db_session() as db:
            jobs = list(
                db.scalars(
                    select(AgentJob)
                    .where(AgentJob.user_id == user.id)
                    .order_by(AgentJob.created_at, AgentJob.id)
                )
            )
        assert len(jobs) == 2
        assert {job.target_id for job in jobs} == {uuid.UUID(v1), uuid.UUID(v2)}
        assert all(job.target_type == "communication_version" for job in jobs)
        assert all(job.task_type == "extract_commitments" for job in jobs)
        assert {job.enqueue_key for job in jobs} == {
            f"extract_commitments:communication_version:{v1}",
            f"extract_commitments:communication_version:{v2}",
        }


def test_repeated_append_creates_sequential_versions(tmp_path: Path):
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        _plan, property_id = _seed_context(client, user)
        created = _create_communication(client, property_id)
        assert created.status_code == 201, created.text
        cid = created.json()["id"]
        for content in ("第二版", "第三版"):
            response = client.post(
                f"/api/v1/communications/{cid}/versions",
                json={"content": content},
                headers=support.csrf_headers(),
                cookies=support.csrf_cookies(),
            )
            assert response.status_code == 201, response.text
        detail = client.get(f"/api/v1/communications/{cid}").json()
        assert [version["version_no"] for version in detail["versions"]] == [1, 2, 3]
        assert [version["content"] for version in detail["versions"]] == [
            "沟通",
            "第二版",
            "第三版",
        ]
