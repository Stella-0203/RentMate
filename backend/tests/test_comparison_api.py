"""M10-A CMP-01/02/03/04/05/06 API tests."""

import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests import _m10_support as support


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _create_plan(client: TestClient, name: str = "API 计划") -> dict:
    response = client.post(
        "/api/v1/plans",
        json={"name": f"{support.PLAN_PREFIX}{name}-{uuid.uuid4().hex[:6]}", "city": "上海", "area": "徐汇"},
        headers=support.csrf_headers(),
        cookies=support.csrf_cookies(),
    )
    assert response.status_code == 201, response.text
    return response.json()


def _create_property(client: TestClient, plan_id: str, name: str = "房源") -> dict:
    response = client.post(
        f"/api/v1/plans/{plan_id}/properties",
        json={"name": name},
        headers=support.csrf_headers(),
        cookies=support.csrf_cookies(),
    )
    assert response.status_code == 201, response.text
    return response.json()


def _create_comparison(client: TestClient, plan_id: str, body: dict | None = None):
    return client.post(
        f"/api/v1/plans/{plan_id}/comparisons",
        json=body if body is not None else {"name": "方案"},
        headers=support.csrf_headers(),
        cookies=support.csrf_cookies(),
    )


def _csrf_write(client: TestClient, method: str, path: str, body: dict | None = None):
    return client.request(
        method.upper(),
        path,
        json=body,
        headers=support.csrf_headers(),
        cookies=support.csrf_cookies(),
    )


def test_create_list_get_update_and_property_flow(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        plan = _create_plan(client)
        first = _create_property(client, plan["id"], "甲")
        second = _create_property(client, plan["id"], "乙")

        created = _create_comparison(
            client,
            plan["id"],
            {"name": "主方案", "property_ids": [first["id"]]},
        )
        assert created.status_code == 201, created.text
        body = created.json()
        assert body["plan_id"] == plan["id"]
        assert body["name"] == "主方案"
        assert body["property_ids"] == [first["id"]]
        assert [
            (item["name"], item["item_code"], item["source"], item["sort_order"])
            for item in body["dimensions"]
        ] == [
            ("租金", "rent_monthly", "default", 1),
            ("押金", "deposit_amount", "default", 2),
        ]

        listed = client.get(f"/api/v1/plans/{plan['id']}/comparisons")
        assert listed.status_code == 200, listed.text
        assert [item["id"] for item in listed.json()["items"]] == [body["id"]]

        detail = client.get(f"/api/v1/comparisons/{body['id']}")
        assert detail.status_code == 200, detail.text
        assert detail.json() == body

        patched = _csrf_write(
            client,
            "patch",
            f"/api/v1/comparisons/{body['id']}",
            {
                "dimensions": [
                    {"name": "押金", "item_code": "deposit_amount", "source": "default", "sort_order": 8},
                    {"name": "楼层", "source": "custom", "sort_order": 2},
                ]
            },
        )
        assert patched.status_code == 200, patched.text
        assert [
            (item["name"], item["source"], item["sort_order"])
            for item in patched.json()["dimensions"]
        ] == [("押金", "default", 1), ("楼层", "custom", 2)]

        added = _csrf_write(
            client,
            "post",
            f"/api/v1/comparisons/{body['id']}/properties",
            {"property_id": second["id"]},
        )
        assert added.status_code == 200, added.text
        assert set(added.json()["property_ids"]) == {first["id"], second["id"]}

        removed = _csrf_write(
            client,
            "delete",
            f"/api/v1/comparisons/{body['id']}/properties/{second['id']}",
        )
        assert removed.status_code == 204, removed.text
        assert removed.content == b""
        assert client.get(f"/api/v1/comparisons/{body['id']}").json()["property_ids"] == [first["id"]]


def test_write_routes_require_csrf(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        plan = _create_plan(client)
        property_row = _create_property(client, plan["id"])
        created = _create_comparison(client, plan["id"]).json()

        cases = (
            ("post", f"/api/v1/plans/{plan['id']}/comparisons", {"name": "无 CSRF"}),
            (
                "patch",
                f"/api/v1/comparisons/{created['id']}",
                {"dimensions": []},
            ),
            (
                "post",
                f"/api/v1/comparisons/{created['id']}/properties",
                {"property_id": property_row["id"]},
            ),
            (
                "delete",
                f"/api/v1/comparisons/{created['id']}/properties/{property_row['id']}",
                None,
            ),
        )
        for method, path, body in cases:
            response = client.request(method.upper(), path, json=body)
            assert response.status_code == 403, (method, path, response.text)
            assert response.json()["code"] == "CSRF_INVALID"


def test_validation_errors(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        plan = _create_plan(client)
        first = _create_property(client, plan["id"], "甲")
        other_plan = _create_plan(client, "另一个计划")
        other_property = _create_property(client, other_plan["id"], "乙")

        for body in (
            {},
            {"name": ""},
            {"name": "x" * 121},
            {"name": "方案", "unknown": True},
        ):
            response = _create_comparison(client, plan["id"], body)
            assert response.status_code == 422, (body, response.text)
            assert response.json()["code"] == "VALIDATION_FAILED"

        duplicate = _create_comparison(
            client,
            plan["id"],
            {"name": "重复", "property_ids": [first["id"], first["id"]]},
        )
        assert duplicate.status_code == 422
        assert duplicate.json()["code"] == "VALIDATION_FAILED"

        cross_plan = _create_comparison(
            client,
            plan["id"],
            {"name": "跨计划", "property_ids": [other_property["id"]]},
        )
        assert cross_plan.status_code == 422
        assert cross_plan.json()["code"] == "VALIDATION_FAILED"

        created = _create_comparison(client, plan["id"]).json()
        bad_source = _csrf_write(
            client,
            "patch",
            f"/api/v1/comparisons/{created['id']}",
            {"dimensions": [{"name": "租金", "item_code": "rent_monthly", "source": "bogus", "sort_order": 1}]},
        )
        assert bad_source.status_code == 422

        default_mismatch = _csrf_write(
            client,
            "patch",
            f"/api/v1/comparisons/{created['id']}",
            {"dimensions": [{"name": "租金", "item_code": "rent_amount", "source": "default", "sort_order": 1}]},
        )
        assert default_mismatch.status_code == 422
        assert default_mismatch.json()["code"] == "VALIDATION_FAILED"


def test_cross_user_access_is_404_overreach(tmp_path: Path):
    owner = support.new_user()
    stranger = support.new_user()
    support.provision_user(owner)
    support.provision_user(stranger)

    with support.api_client(tmp_path, owner) as owner_client:
        plan = _create_plan(owner_client)
        property_row = _create_property(owner_client, plan["id"])
        created = _create_comparison(
            owner_client,
            plan["id"],
            {"name": "私有", "property_ids": [property_row["id"]]},
        ).json()

    with support.api_client(tmp_path, stranger) as client:
        for method, path, body in (
            ("get", f"/api/v1/plans/{plan['id']}/comparisons", None),
            ("get", f"/api/v1/comparisons/{created['id']}", None),
            ("patch", f"/api/v1/comparisons/{created['id']}", {"dimensions": []}),
            (
                "post",
                f"/api/v1/comparisons/{created['id']}/properties",
                {"property_id": property_row["id"]},
            ),
            (
                "delete",
                f"/api/v1/comparisons/{created['id']}/properties/{property_row['id']}",
                None,
            ),
        ):
            if method == "get":
                response = client.get(path)
            else:
                response = _csrf_write(client, method, path, body)
            assert response.status_code == 404, (method, path, response.text)
            assert response.json()["code"] == "OVERREACH"

    with support.api_client(tmp_path, owner) as owner_client:
        assert owner_client.get(f"/api/v1/comparisons/{uuid.uuid4()}").status_code == 404


def test_m10_b_routes_are_registered(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        plan = _create_plan(client)
        created = _create_comparison(client, plan["id"]).json()

        generate = _csrf_write(
            client, "post", f"/api/v1/comparisons/{created['id']}/generate"
        )
        assert generate.status_code == 422
        assert generate.json()["code"] == "VALIDATION_FAILED"

        results = client.get(f"/api/v1/comparisons/{created['id']}/results")
        assert results.status_code == 200
        assert results.json() == {"items": []}


def test_create_keeps_requested_property_order_and_later_add_appends(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        plan = _create_plan(client, "顺序")
        created = [_create_property(client, plan["id"], f"房源{index}") for index in range(4)]
        # Request in descending id order so the UUID order can never equal it.
        requested = sorted((row["id"] for row in created), reverse=True)

        response = _create_comparison(
            client, plan["id"], {"name": "顺序", "property_ids": requested}
        )
        assert response.status_code == 201, response.text
        comparison_id = response.json()["id"]
        assert response.json()["property_ids"] == requested
        assert client.get(f"/api/v1/comparisons/{comparison_id}").json()["property_ids"] == requested
        listing = client.get(f"/api/v1/plans/{plan['id']}/comparisons").json()["items"]
        assert [item["id"] for item in listing] == [comparison_id]
        assert listing[0]["property_ids"] == requested

        # A property added later through CMP-05 goes to the end, not before the batch.
        fifth = _create_property(client, plan["id"], "房源4")
        added = _csrf_write(
            client,
            "post",
            f"/api/v1/comparisons/{comparison_id}/properties",
            {"property_id": fifth["id"]},
        )
        expected = [*requested, fifth["id"]]
        assert added.status_code == 200, added.text
        assert added.json()["property_ids"] == expected

        # The generated matrix follows the same column order.
        result = support.generate(client, comparison_id, "m10b-order-generate-01")
        assert result.status_code == 200, result.text
        assert [column["property_id"] for column in result.json()["columns"]] == expected
        assert all(
            [cell["property_id"] for cell in row["cells"]] == expected
            for row in result.json()["rows"]
        )
