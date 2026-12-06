"""M08 layer-3 API tests for VER-01..07 on the real 0011 schema."""

import json
import uuid
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.verification.schemas import (
    UnlinkedClaimView,
    VerificationItemView,
    VerificationTaskView,
)
from tests import _m08_support as support

_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}


@pytest.fixture(scope="module", autouse=True)
def _tables():
    support.verify_m08_tables()
    yield


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _headers(**extra: str) -> dict[str, str]:
    return {**support.csrf_headers(), **extra}


def _seed_property(client: TestClient) -> tuple[str, str]:
    plan = client.post(
        "/api/v1/plans",
        json={"name": f"m08-api-plan-{uuid.uuid4().hex[:8]}"},
        headers=_headers(),
        cookies=support.csrf_cookies(),
    )
    assert plan.status_code == 201, plan.text
    plan_id = plan.json()["id"]
    prop = client.post(
        f"/api/v1/plans/{plan_id}/properties",
        json={"name": f"m08-api-房源-{uuid.uuid4().hex[:8]}"},
        headers=_headers(),
        cookies=support.csrf_cookies(),
    )
    assert prop.status_code == 201, prop.text
    return plan_id, prop.json()["id"]


def _upload_material(client: TestClient, property_id: str, text: str = "合同：租金 4500 元/月") -> str:
    response = client.post(
        f"/api/v1/properties/{property_id}/materials",
        json={"content_text": text},
        headers=_headers(),
        cookies=support.csrf_cookies(),
    )
    assert response.status_code == 202, response.text
    return response.json()["material"]["id"]


def _create_item(
    client: TestClient,
    property_id: str,
    *,
    item_code: str = "rent",
    value_text: str = "4500 元/月",
    confirm: bool = False,
) -> str:
    response = client.post(
        f"/api/v1/properties/{property_id}/items",
        json={
            "item_code": item_code,
            "name": f"档案-{item_code}",
            "category": "费用",
            "nature": "费用信息",
            "value_type": "text",
            "value_text": value_text,
        },
        headers=_headers(),
        cookies=support.csrf_cookies(),
    )
    assert response.status_code == 201, response.text
    item_id = response.json()["id"]
    if confirm:
        confirmed = client.post(
            f"/api/v1/items/{item_id}/confirm",
            json={"version": 1},
            headers=_headers(),
            cookies=support.csrf_cookies(),
        )
        assert confirmed.status_code == 200, confirmed.text
    return item_id


def _create_task(client: TestClient, property_id: str, material_id: str, key: str):
    return client.post(
        f"/api/v1/properties/{property_id}/verifications",
        json={"material_id": material_id},
        headers=_headers(**{"Idempotency-Key": key}),
        cookies=support.csrf_cookies(),
    )


def test_disposition_and_archive_link_commit_failure_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        _, property_id = _seed_property(client)
        material_id = _upload_material(client, property_id)
        created = _create_task(
            client, property_id, material_id, f"m08-api-commit-{uuid.uuid4()}"
        )
        assert created.status_code == 202, created.text
        task_id = created.json()["verification_id"]
        task = client.get(f"/api/v1/verifications/{task_id}").json()
        item_id = task["items"][0]["id"]
        archive_item_id = _create_item(
            client, property_id, item_code="floor", value_text="中楼层"
        )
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
                f"/api/v1/verification-items/{item_id}/disposition",
                json={"action": "ignore"},
                headers=_headers(),
                cookies=support.csrf_cookies(),
            )
        armed["on"] = False
        assert client.get(f"/api/v1/verification-items/{item_id}").json()["disposition"] == "pending"

        armed["on"] = True
        with pytest.raises(RuntimeError, match="db commit failed"):
            client.post(
                f"/api/v1/verification-items/{item_id}/archive-link",
                json={"archive_item_id": archive_item_id},
                headers=_headers(),
                cookies=support.csrf_cookies(),
            )
        armed["on"] = False
        assert client.get(f"/api/v1/verification-items/{item_id}").json()["archive_link_status"] == "unlinked"


def test_ver_01_to_04_real_job_idempotency_and_dto(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        _, property_id = _seed_property(client)
        material_id = _upload_material(client, property_id)
        key = f"m08-api-idem-{uuid.uuid4()}"

        created = _create_task(client, property_id, material_id, key)
        assert created.status_code == 202, created.text
        body = created.json()
        assert set(body) == {"verification_id", "job_id", "replayed"}
        assert body["replayed"] is False
        task_id = body["verification_id"]
        job_id = body["job_id"]

        with support.db_session() as db:
            task = db.execute(
                text(
                    "SELECT id, contract_material_id, created_by, completed_at "
                    "FROM verification_tasks WHERE id=:id"
                ),
                {"id": task_id},
            ).mappings().one()
            assert str(task["contract_material_id"]) == material_id
            assert str(task["created_by"]) == str(user.id)
            assert task["completed_at"] is None
            item_count = db.execute(
                text("SELECT count(*) FROM verification_items WHERE task_id=:id"),
                {"id": task_id},
            ).scalar_one()
            assert item_count == 10
            job = db.execute(
                text(
                    "SELECT status, task_type, target_type, target_id "
                    "FROM agent_jobs WHERE id=:id"
                ),
                {"id": job_id},
            ).mappings().one()
            assert job["status"] == "queued"
            assert job["task_type"] == "extract_contract_items"
            assert job["target_type"] == "verification_task"
            assert str(job["target_id"]) == task_id

        replay = _create_task(client, property_id, material_id, key)
        assert replay.status_code == 200, replay.text
        assert replay.json() == {
            "verification_id": task_id,
            "job_id": job_id,
            "replayed": True,
        }
        with support.db_session() as db:
            job_count = db.execute(
                text(
                    "SELECT count(*) FROM agent_jobs "
                    "WHERE target_type='verification_task' AND target_id=:id"
                ),
                {"id": task_id},
            ).scalar_one()
            assert job_count == 1

        listing = client.get(f"/api/v1/properties/{property_id}/verifications")
        assert listing.status_code == 200, listing.text
        assert set(listing.json()) == {"items"}
        assert listing.json()["items"] == [
            {
                "id": task_id,
                "material_id": material_id,
                "status": "processing",
                "closed_reason": None,
                "supersedes_task_id": None,
            }
        ]

        detail = client.get(f"/api/v1/verifications/{task_id}")
        assert detail.status_code == 200, detail.text
        task_body = detail.json()
        assert set(task_body) == set(VerificationTaskView.model_fields)
        assert task_body["status"] == "processing"
        assert len(task_body["items"]) == 10
        assert task_body["unlinked_claims"] == []
        assert {row["item_code"] for row in task_body["items"]} == {
            "rent", "deposit", "payment_cycle", "other_fees", "lease_term",
            "handover", "repair", "usage_limit", "early_exit", "deposit_refund",
        }

        first_item = task_body["items"][0]
        assert set(first_item) == set(VerificationItemView.model_fields)
        assert first_item["archive_link_status"] == "unlinked"
        assert first_item["archive_value"] is None
        assert first_item["archive_item_id"] is None
        assert first_item["text_match"] is None
        assert first_item["display_hint"] == "未检索到相关条款"

        single = client.get(f"/api/v1/verification-items/{first_item['id']}")
        assert single.status_code == 200, single.text
        assert set(single.json()) == set(VerificationItemView.model_fields)

        conflict = _create_task(client, property_id, material_id, f"m08-api-other-{uuid.uuid4()}")
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "STATE_ILLEGAL"


def test_ver_05_auto_complete_and_state_guards(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        _, property_id = _seed_property(client)
        material_id = _upload_material(client, property_id)
        created = _create_task(client, property_id, material_id, f"m08-api-state-{uuid.uuid4()}")
        assert created.status_code == 202, created.text
        task_id = created.json()["verification_id"]
        items = client.get(f"/api/v1/verifications/{task_id}").json()["items"]

        first = client.post(
            f"/api/v1/verification-items/{items[0]['id']}/disposition",
            json={"action": "manual", "excerpt": "手填租金", "note": "附件"},
            headers=_headers(),
            cookies=support.csrf_cookies(),
        )
        assert first.status_code == 200, first.text
        assert first.json()["disposition"] == "modified"
        assert first.json()["manual_excerpt"] == "手填租金"
        assert first.json()["excerpt"] is None
        assert first.json()["text_match"] is None

        for item in items[1:-1]:
            response = client.post(
                f"/api/v1/verification-items/{item['id']}/disposition",
                json={"action": "ignore"},
                headers=_headers(),
                cookies=support.csrf_cookies(),
            )
            assert response.status_code == 200, response.text

        still_processing = client.get(f"/api/v1/verifications/{task_id}")
        assert still_processing.json()["status"] == "processing"

        last = client.post(
            f"/api/v1/verification-items/{items[-1]['id']}/disposition",
            json={"action": "accept"},
            headers=_headers(),
            cookies=support.csrf_cookies(),
        )
        assert last.status_code == 200, last.text
        assert last.json()["disposition"] == "accepted"
        assert client.get(f"/api/v1/verifications/{task_id}").json()["status"] == "completed"

        repeated = client.post(
            f"/api/v1/verification-items/{items[-1]['id']}/disposition",
            json={"action": "accept"},
            headers=_headers(),
            cookies=support.csrf_cookies(),
        )
        assert repeated.status_code == 409
        assert repeated.json()["code"] == "STATE_ILLEGAL"

        linked = client.post(
            f"/api/v1/verification-items/{items[-2]['id']}/archive-link",
            json={"archive_item_id": str(uuid.uuid4())},
            headers=_headers(),
            cookies=support.csrf_cookies(),
        )
        assert linked.status_code == 409
        assert linked.json()["code"] == "STATE_ILLEGAL"


def test_ver_03_snapshot_and_ver_06_07_archive_link(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        _, property_id = _seed_property(client)
        material_id = _upload_material(client, property_id)
        archive_item_id = _create_item(client, property_id, item_code="rent", value_text="4500 元/月")
        created = _create_task(client, property_id, material_id, f"m08-api-link-{uuid.uuid4()}")
        assert created.status_code == 202, created.text
        task_id = created.json()["verification_id"]
        task = client.get(f"/api/v1/verifications/{task_id}").json()
        rent = next(item for item in task["items"] if item["item_code"] == "rent")
        assert rent["archive_link_status"] == "linked"
        assert rent["archive_item_id"] == archive_item_id
        assert rent["archive_value"] is None
        assert rent["text_match"] is None
        assert rent["display_hint"] == "档案信息待确认，无法对照"

        # Confirming the M04 item later must not rewrite the M08 snapshot.
        confirmed = client.post(
            f"/api/v1/items/{archive_item_id}/confirm",
            json={"version": 1},
            headers=_headers(),
            cookies=support.csrf_cookies(),
        )
        assert confirmed.status_code == 200, confirmed.text
        after_confirm = client.get(f"/api/v1/verifications/{task_id}").json()
        rent_after = next(item for item in after_confirm["items"] if item["item_code"] == "rent")
        assert rent_after["archive_link_status"] == "linked"
        assert rent_after["archive_value"] is None
        assert rent_after["text_match"] is None
        assert rent_after["display_hint"] == "档案信息待确认，无法对照"

        cleared = client.delete(
            f"/api/v1/verification-items/{rent['id']}/archive-link",
            headers=_headers(),
            cookies=support.csrf_cookies(),
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["archive_link_status"] == "unlinked"
        assert cleared.json()["archive_item_id"] is None
        assert cleared.json()["archive_value"] is None
        assert cleared.json()["text_match"] is None
        assert cleared.json()["display_hint"] == "未检索到相关条款"

        cleared_again = client.delete(
            f"/api/v1/verification-items/{rent['id']}/archive-link",
            headers=_headers(),
            cookies=support.csrf_cookies(),
        )
        assert cleared_again.status_code == 200
        assert cleared_again.json()["archive_link_status"] == "unlinked"

        linked_again = client.post(
            f"/api/v1/verification-items/{rent['id']}/archive-link",
            json={"archive_item_id": archive_item_id},
            headers=_headers(),
            cookies=support.csrf_cookies(),
        )
        assert linked_again.status_code == 200, linked_again.text
        assert linked_again.json()["archive_link_status"] == "linked"
        assert linked_again.json()["archive_value"] == "4500 元/月"
        assert linked_again.json()["text_match"] is None
        assert [e["role"] for e in linked_again.json()["evidence"]] == ["archive"]

        _, other_property = _seed_property(client)
        foreign_item = _create_item(client, other_property)
        cross_property = client.post(
            f"/api/v1/verification-items/{rent['id']}/archive-link",
            json={"archive_item_id": foreign_item},
            headers=_headers(),
            cookies=support.csrf_cookies(),
        )
        assert cross_property.status_code == 404
        assert cross_property.json()["code"] == "OVERREACH"


def test_auth_ownership_validation_and_500(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        plan_id, property_id = _seed_property(client)
        material_id = _upload_material(client, property_id)
        created = _create_task(client, property_id, material_id, f"m08-api-errors-{uuid.uuid4()}")
        assert created.status_code == 202, created.text
        task_id = created.json()["verification_id"]
        item_id = client.get(f"/api/v1/verifications/{task_id}").json()["items"][0]["id"]

        missing_csrf = client.post(
            f"/api/v1/properties/{property_id}/verifications",
            json={"material_id": material_id},
            headers={"Idempotency-Key": f"m08-api-csrf-{uuid.uuid4()}"},
        )
        assert missing_csrf.status_code == 403
        assert missing_csrf.json()["code"] == "CSRF_INVALID"

        missing_key = client.post(
            f"/api/v1/properties/{property_id}/verifications",
            json={"material_id": material_id},
            headers=_headers(),
            cookies=support.csrf_cookies(),
        )
        assert missing_key.status_code == 422
        assert missing_key.json()["code"] == "VALIDATION_FAILED"

        missing_material = client.post(
            f"/api/v1/properties/{property_id}/verifications",
            json={},
            headers=_headers(**{"Idempotency-Key": f"m08-api-missing-{uuid.uuid4()}"}),
            cookies=support.csrf_cookies(),
        )
        assert missing_material.status_code == 422

        bad_action = client.post(
            f"/api/v1/verification-items/{item_id}/disposition",
            json={"action": "not-an-action"},
            headers=_headers(),
            cookies=support.csrf_cookies(),
        )
        assert bad_action.status_code == 422

        other_property = client.post(
            f"/api/v1/plans/{plan_id}/properties",
            json={"name": f"m08-api-other-property-{uuid.uuid4().hex[:8]}"},
            headers=_headers(),
            cookies=support.csrf_cookies(),
        )
        assert other_property.status_code == 201, other_property.text
        not_linked = _create_task(
            client,
            other_property.json()["id"],
            material_id,
            f"m08-api-not-linked-{uuid.uuid4()}",
        )
        assert not_linked.status_code == 422
        assert not_linked.json()["code"] == "VALIDATION_FAILED"

        unauthenticated = support.unauthenticated_client(tmp_path)
        with unauthenticated:
            no_session = unauthenticated.get(f"/api/v1/verifications/{task_id}")
        assert no_session.status_code == 401
        assert no_session.json()["code"] == "AUTH_REQUIRED"

    stranger = support.new_user()
    support.provision_user(stranger)
    with support.api_client(tmp_path, stranger) as other:
        assert other.get(f"/api/v1/verifications/{task_id}").status_code == 404
        assert other.get(f"/api/v1/verification-items/{item_id}").status_code == 404
        assert other.get(f"/api/v1/properties/{property_id}/verifications").status_code == 404
        denied = other.post(
            f"/api/v1/verification-items/{item_id}/disposition",
            json={"action": "ignore"},
            headers=_headers(),
            cookies=support.csrf_cookies(),
        )
        assert denied.status_code == 404
        assert denied.json()["code"] == "OVERREACH"

    with support.api_client(tmp_path, user) as client:
        with support.db_session() as db:
            db.execute(
                text("DELETE FROM verification_items WHERE id=:id"),
                {"id": item_id},
            )
            db.commit()
        broken = client.get(f"/api/v1/verifications/{task_id}")
        assert broken.status_code == 500
        assert broken.json()["code"] == "INTERNAL_ERROR"

        missing = client.get(f"/api/v1/verifications/{uuid.uuid4()}")
        assert missing.status_code == 404
        assert missing.json()["code"] == "OVERREACH"


def test_openapi_m08_operations_match_contract(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        actual = client.app.openapi()
    static = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "API_OPENAPI_V1.yaml").read_text(encoding="utf-8")
    )

    def ops(spec: dict, *, strip_prefix: bool = False) -> set[tuple[str, str]]:
        found: set[tuple[str, str]] = set()
        for path, node in spec["paths"].items():
            if "verification" not in path:
                continue
            if strip_prefix:
                path = path.removeprefix("/api/v1")
            for method in node:
                if method in _METHODS:
                    found.add((path, method))
        return found

    assert ops(actual, strip_prefix=True) == ops(static)
    assert not any("complete" in path for path, _ in ops(actual, strip_prefix=True))
    assert {"200", "202"} <= set(
        actual["paths"]["/api/v1/properties/{pid}/verifications"]["post"]["responses"]
    )

    root = Path(__file__).resolve().parents[2]
    task_mock = json.loads((root / "mock/fixtures/verification_task.json").read_text(encoding="utf-8"))
    task_mock.pop("_scenario", None)
    assert set(task_mock) == set(VerificationTaskView.model_fields)
    assert set(task_mock["items"][0]) == set(VerificationItemView.model_fields)
    assert set(task_mock["unlinked_claims"][0]) == set(UnlinkedClaimView.model_fields)
    for name in ("verification_archive_link.json", "verification_archive_unlink.json"):
        fixture = json.loads((root / "mock/fixtures" / name).read_text(encoding="utf-8"))
        fixture.pop("_scenario", None)
        assert set(fixture) == set(VerificationItemView.model_fields)
