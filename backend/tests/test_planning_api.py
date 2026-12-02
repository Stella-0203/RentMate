"""M02 layer-3 API tests with fake users and CSRF token pairs."""

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.modules.planning.models import RentalPlan, Requirement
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


def _create_requirement(client: TestClient, plan_id: str, **overrides):
    body = {"name": "预算", "kind": "hard", "dimension": "租金"}
    body.update(overrides)
    return client.post(
        f"/api/v1/plans/{plan_id}/requirements",
        json=body,
        headers=support.csrf_headers(),
        cookies=support.csrf_cookies(),
    )


def _patch(client: TestClient, path: str, body: dict):
    return client.patch(
        path,
        json=body,
        headers=support.csrf_headers(),
        cookies=support.csrf_cookies(),
    )


def _assert_validation_field(response, field: str) -> None:
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "VALIDATION_FAILED"
    assert any(
        item.get("field") == field for item in response.json()["details"]
    ), response.text


def _as_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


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


def test_patch_null_semantics(tmp_path: Path):
    """Required fields reject explicit null; nullable fields clear; absent keeps."""
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        plan = _create_plan(client, user, city="上海", area="徐汇", note="备注")
        assert plan.status_code == 201, plan.text
        plan_id = plan.json()["id"]

        _assert_validation_field(
            _patch(client, f"/api/v1/plans/{plan_id}", {"name": None}), "name"
        )
        assert client.get(f"/api/v1/plans/{plan_id}").json()["name"] == "m02m03-plan"

        cleared_plan = _patch(
            client,
            f"/api/v1/plans/{plan_id}",
            {"city": None, "area": None, "note": None},
        )
        assert cleared_plan.status_code == 200, cleared_plan.text
        assert cleared_plan.json()["city"] is None
        assert cleared_plan.json()["area"] is None
        assert cleared_plan.json()["note"] is None

        req = _create_requirement(
            client,
            plan_id,
            content="含家具",
            unit="元",
            operator="<=",
            value_number=4500,
            value_text="四千五",
            item_code="rent",
            importance=2,
        )
        assert req.status_code == 201, req.text
        rid = req.json()["id"]

        for body, field in (
            ({"name": None}, "name"),
            ({"dimension": None}, "dimension"),
            ({"kind": None}, "kind"),
            ({"status": None}, "status"),
        ):
            _assert_validation_field(
                _patch(client, f"/api/v1/requirements/{rid}", body), field
            )

        cleared_req = _patch(
            client,
            f"/api/v1/requirements/{rid}",
            {
                "content": None,
                "unit": None,
                "operator": None,
                "value_number": None,
                "value_text": None,
                "item_code": None,
                "importance": None,
            },
        )
        assert cleared_req.status_code == 200, cleared_req.text
        assert cleared_req.json()["content"] is None
        assert cleared_req.json()["unit"] is None
        assert cleared_req.json()["operator"] is None
        assert cleared_req.json()["value_number"] is None
        assert cleared_req.json()["value_text"] is None
        assert cleared_req.json()["item_code"] is None
        assert cleared_req.json()["importance"] is None

        restored = _patch(
            client, f"/api/v1/requirements/{rid}", {"value_number": 5000}
        )
        assert restored.status_code == 200, restored.text
        absent = _patch(client, f"/api/v1/requirements/{rid}", {})
        assert absent.status_code == 200, absent.text
        assert absent.json()["value_number"] == 5000
        assert absent.json()["name"] == "预算"


def test_value_number_boundaries_and_clear(tmp_path: Path):
    """Numeric(14,4) boundaries map to 422, not 500; null clears the column."""
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        plan_id = _create_plan(client, user).json()["id"]
        for value in (1e100, 10000000000, -10000000000, "not-a-number"):
            response = _create_requirement(
                client, plan_id, value_number=value
            )
            _assert_validation_field(response, "value_number")

        boundary = _create_requirement(
            client, plan_id, value_number=9999999999.9999
        )
        assert boundary.status_code == 201, boundary.text
        assert boundary.json()["value_number"] == pytest.approx(9999999999.9999)

        normal = _create_requirement(client, plan_id, value_number=4500.12345)
        assert normal.status_code == 201, normal.text
        assert normal.json()["value_number"] == 4500.1235

        with support.db_session() as db:
            stored = db.get(Requirement, uuid.UUID(boundary.json()["id"]))
            assert stored is not None
            assert stored.value_num == Decimal("9999999999.9999")

        cleared = _patch(
            client,
            f"/api/v1/requirements/{normal.json()['id']}",
            {"value_number": None},
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["value_number"] is None
        with support.db_session() as db:
            stored = db.get(Requirement, uuid.UUID(normal.json()["id"]))
            assert stored is not None and stored.value_num is None


def test_requirement_status_filter_and_pagination(tmp_path: Path):
    """status filter validates active/shelved and keeps total on the filtered set."""
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        plan_id = _create_plan(client, user).json()["id"]
        active_one = _create_requirement(client, plan_id, name="预算").json()
        active_two = _create_requirement(client, plan_id, name="通勤").json()
        shelved = _create_requirement(client, plan_id, name="宠物").json()
        assert _patch(
            client, f"/api/v1/requirements/{shelved['id']}", {"status": "shelved"}
        ).status_code == 200

        listing = client.get(f"/api/v1/plans/{plan_id}/requirements").json()
        assert listing["total"] == 3 and len(listing["items"]) == 3

        active = client.get(
            f"/api/v1/plans/{plan_id}/requirements?status=active"
        ).json()
        assert active["total"] == 2
        assert {item["id"] for item in active["items"]} == {
            active_one["id"],
            active_two["id"],
        }
        assert all(item["status"] == "active" for item in active["items"])

        shelved_list = client.get(
            f"/api/v1/plans/{plan_id}/requirements?status=shelved"
        ).json()
        assert shelved_list["total"] == 1
        assert [item["id"] for item in shelved_list["items"]] == [shelved["id"]]

        first_page = client.get(
            f"/api/v1/plans/{plan_id}/requirements?status=active&page=1&size=1"
        ).json()
        second_page = client.get(
            f"/api/v1/plans/{plan_id}/requirements?status=active&page=2&size=1"
        ).json()
        assert first_page["total"] == second_page["total"] == 2
        assert len(first_page["items"]) == len(second_page["items"]) == 1
        assert first_page["items"][0]["id"] != second_page["items"][0]["id"]

        for value in ("deleted", "archived"):
            _assert_validation_field(
                client.get(
                    f"/api/v1/plans/{plan_id}/requirements?status={value}"
                ),
                "status",
            )


def test_value_number_rounding_overflow_and_non_finite(tmp_path: Path):
    """Rounding past the upper bound and non-finite floats are 422, never 500."""
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        plan_id = _create_plan(client, user).json()["id"]
        for value in (9999999999.99995, -9999999999.99995):
            _assert_validation_field(
                _create_requirement(client, plan_id, value_number=value),
                "value_number",
            )

        # httpx's json= encoder rejects non-finite floats; send the raw JSON
        # tokens so the request reaches the application validator.
        for literal in ("NaN", "Infinity", "-Infinity"):
            content = (
                '{"name":"预算","kind":"hard","dimension":"租金",'
                '"value_number":' + literal + '}'
            )
            _assert_validation_field(
                client.post(
                    f"/api/v1/plans/{plan_id}/requirements",
                    content=content,
                    headers={
                        **support.csrf_headers(),
                        "content-type": "application/json",
                    },
                    cookies=support.csrf_cookies(),
                ),
                "value_number",
            )


def test_deleted_requirement_is_not_listable(tmp_path: Path):
    """deleted is a lifecycle state, not a normal list filter."""
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        plan_id = _create_plan(client, user).json()["id"]
        active = _create_requirement(client, plan_id, name="保留").json()
        deleted = _create_requirement(client, plan_id, name="待删").json()
        response = client.delete(
            f"/api/v1/requirements/{deleted['id']}",
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert response.status_code == 204, response.text

        listing = client.get(f"/api/v1/plans/{plan_id}/requirements").json()
        assert listing["total"] == 1
        assert [item["id"] for item in listing["items"]] == [active["id"]]

        active_list = client.get(
            f"/api/v1/plans/{plan_id}/requirements?status=active"
        ).json()
        assert active_list["total"] == 1
        assert [item["id"] for item in active_list["items"]] == [active["id"]]

        for value in ("deleted", "archived"):
            _assert_validation_field(
                client.get(
                    f"/api/v1/plans/{plan_id}/requirements?status={value}"
                ),
                "status",
            )


def test_repeat_delete_and_patch_deleted_are_state_illegal(tmp_path: Path):
    """Deleted is terminal: repeat DELETE and PATCH return 409 STATE_ILLEGAL."""
    user = support.new_user()
    with support.api_client(tmp_path, user) as client:
        plan_id = _create_plan(client, user).json()["id"]
        rid = _create_requirement(client, plan_id).json()["id"]
        headers = support.csrf_headers()
        cookies = support.csrf_cookies()

        first = client.delete(
            f"/api/v1/requirements/{rid}", headers=headers, cookies=cookies
        )
        assert first.status_code == 204, first.text

        second = client.delete(
            f"/api/v1/requirements/{rid}", headers=headers, cookies=cookies
        )
        assert second.status_code == 409, second.text
        assert second.json()["code"] == "STATE_ILLEGAL"

        patched = _patch(client, f"/api/v1/requirements/{rid}", {"name": "改后"})
        assert patched.status_code == 409, patched.text
        assert patched.json()["code"] == "STATE_ILLEGAL"

        with support.db_session() as db:
            stored = db.get(Requirement, uuid.UUID(rid))
            assert stored is not None
            assert stored.status == "deleted"
            assert stored.name == "预算"


def test_patch_and_soft_delete_persist_updated_at(tmp_path: Path):
    """PATCH/soft delete write updated_at to the DB; no-op PATCH keeps it."""
    user = support.new_user()
    old = datetime(2020, 1, 1, tzinfo=timezone.utc)
    with support.api_client(tmp_path, user) as client:
        plan_id = _create_plan(client, user).json()["id"]
        rid = _create_requirement(client, plan_id).json()["id"]

        with support.db_session() as db:
            plan = db.get(RentalPlan, uuid.UUID(plan_id))
            req = db.get(Requirement, uuid.UUID(rid))
            assert plan is not None and req is not None
            plan.updated_at = old
            req.updated_at = old
            db.commit()

        changed_plan = _patch(
            client, f"/api/v1/plans/{plan_id}", {"name": "m02m03-plan-renamed"}
        )
        assert changed_plan.status_code == 200, changed_plan.text
        assert _as_datetime(changed_plan.json()["updated_at"]) > old

        changed_req = _patch(
            client, f"/api/v1/requirements/{rid}", {"name": "预算改"}
        )
        assert changed_req.status_code == 200, changed_req.text
        assert _as_datetime(changed_req.json()["updated_at"]) > old

        with support.db_session() as db:
            plan = db.get(RentalPlan, uuid.UUID(plan_id))
            req = db.get(Requirement, uuid.UUID(rid))
            assert plan is not None and req is not None
            assert plan.updated_at > old
            assert req.updated_at > old
            plan.updated_at = old
            req.updated_at = old
            db.commit()

        assert _patch(client, f"/api/v1/plans/{plan_id}", {}).status_code == 200
        assert _patch(client, f"/api/v1/requirements/{rid}", {}).status_code == 200
        with support.db_session() as db:
            plan = db.get(RentalPlan, uuid.UUID(plan_id))
            req = db.get(Requirement, uuid.UUID(rid))
            assert plan is not None and req is not None
            assert plan.updated_at == old
            assert req.updated_at == old
            req.updated_at = old
            db.commit()

        deleted = client.delete(
            f"/api/v1/requirements/{rid}",
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert deleted.status_code == 204, deleted.text
        with support.db_session() as db:
            req = db.get(Requirement, uuid.UUID(rid))
            assert req is not None
            assert req.status == "deleted"
            assert req.updated_at > old
            assert req.deleted_at == req.updated_at
