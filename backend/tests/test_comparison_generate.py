"""CMP-07 integration tests on the real PostgreSQL schema."""

import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text

from app.modules.archive import items_service, recheck_service
from app.modules.archive.recheck_service import SourceRevision
from tests import _m10_support as support


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _snapshot(result_id: str) -> dict:
    with support.db_session() as db:
        return db.execute(
            text("SELECT snapshot FROM comparison_results WHERE id = :id"),
            {"id": result_id},
        ).scalar_one()


def _assert_no_confirm_status(value) -> None:
    if isinstance(value, dict):
        assert "confirm_status" not in value
        for child in value.values():
            _assert_no_confirm_status(child)
    elif isinstance(value, list):
        for child in value:
            _assert_no_confirm_status(child)


def _row(result: dict, condition: str | None = None):
    for row in result["rows"]:
        if row["condition_label"] == condition:
            return row
    raise AssertionError(f"row not found: {condition}")


def _cell(row: dict, property_id: str):
    for cell in row["cells"]:
        if cell["property_id"] == property_id:
            return cell
    raise AssertionError(f"cell not found: {property_id}")


def test_generate_persists_snapshot_and_cmp08_cmp09_read_it(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        plan, properties = support.create_plan_with_properties(client)
        comparison = support.create_comparison(
            client, plan["id"], property_ids=[row["id"] for row in properties]
        )
        support.create_requirement(
            client,
            plan["id"],
            {
                "name": "预算",
                "kind": "hard",
                "dimension": "租金",
                "operator": "lte",
                "value_number": 4500,
                "item_code": "rent_monthly",
            },
        )
        cheap = support.confirm_item(
            client,
            support.create_item(client, properties[0]["id"], value_number=4200)["id"],
        )
        expensive = support.confirm_item(
            client,
            support.create_item(client, properties[1]["id"], value_number=4800)["id"],
        )

        with support.db_session() as db:
            db.execute(
                text(
                    """
                    INSERT INTO issues (property_id, title, origin, status, created_by)
                    VALUES (:pid, '跟踪问题', 'manual', 'tracking', :uid)
                    """
                ),
                {"pid": properties[0]["id"], "uid": user.id},
            )
            db.execute(
                text(
                    """
                    INSERT INTO issues
                      (property_id, title, origin, status, created_by, resolved_at)
                    VALUES (:pid, '已解决问题', 'manual', 'resolved', :uid, now())
                    """
                ),
                {"pid": properties[1]["id"], "uid": user.id},
            )
            db.commit()

        response = support.generate(client, comparison["id"], "m10b-generate-001")
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["replayed"] is False
        assert result["stale"] is False
        assert result["stale_reason"] == []
        assert result["comparison_id"] == comparison["id"]
        assert {column["property_name"] for column in result["columns"]} == {"甲", "乙"}

        rent = _row(result, None)
        assert rent["dimension"]["item_code"] == "rent_monthly"
        cheap_cell = _cell(rent, properties[0]["id"])
        expensive_cell = _cell(rent, properties[1]["id"])
        assert cheap_cell["info_status"] == "confirmed"
        assert cheap_cell["match_status"] == "match"
        assert cheap_cell["value"] == 4200
        assert cheap_cell["source_item_id"] == cheap["id"]
        assert expensive_cell["info_status"] == "confirmed"
        assert expensive_cell["match_status"] == "mismatch"
        assert expensive_cell["value"] == 4800
        assert expensive_cell["source_item_id"] == expensive["id"]
        _assert_no_confirm_status(result)

        deposit = next(
            row for row in result["rows"] if row["dimension"]["item_code"] == "deposit_amount"
        )
        assert _cell(deposit, properties[0]["id"])["info_status"] == "no_info"
        assert _cell(deposit, properties[1]["id"])["info_status"] == "no_info"
        assert _cell(deposit, properties[0]["id"])["match_status"] is None
        assert _cell(deposit, properties[1]["id"])["match_status"] is None
        assert result["open_issue_count"] == 1

        listing = client.get(f"/api/v1/comparisons/{comparison['id']}/results")
        assert listing.status_code == 200, listing.text
        items = listing.json()["items"]
        assert len(items) == 1
        assert items[0]["id"] == result["id"]
        assert items[0]["stale"] is False
        assert items[0]["stale_reason"] == []

        detail = client.get(f"/api/v1/results/{result['id']}")
        assert detail.status_code == 200, detail.text
        assert detail.json() == {key: value for key, value in result.items() if key != "replayed"}

    snapshot = _snapshot(result["id"])
    assert snapshot["version"] == 1
    assert snapshot["requirements"][0]["item_code"] == "rent_monthly"
    assert "input_state" in snapshot
    assert "condition_labels" in snapshot["rows"][0]
    _assert_no_confirm_status(snapshot)


def test_conditions_and_multi_candidate_snapshot(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        plan, properties = support.create_plan_with_properties(client)
        comparison = support.create_comparison(
            client, plan["id"], property_ids=[row["id"] for row in properties]
        )
        support.create_requirement(
            client,
            plan["id"],
            {
                "name": "预算",
                "kind": "hard",
                "dimension": "租金",
                "operator": "lte",
                "value_number": 4500,
                "item_code": "rent_monthly",
            },
        )
        support.confirm_item(
            client,
            support.create_item(
                client,
                properties[0]["id"],
                value_number=4500,
                condition_label="含 物业费",
            )["id"],
        )
        first = support.create_item(
            client,
            properties[1]["id"],
            value_number=4200,
            condition_label="含  物业费",
        )
        second = support.create_item(
            client,
            properties[1]["id"],
            value_number=4700,
            condition_label="含  物业费",
        )
        support.confirm_item(client, first["id"])
        support.confirm_item(client, second["id"])
        no_fee = support.confirm_item(
            client,
            support.create_item(
                client,
                properties[1]["id"],
                value_number=4800,
                condition_label="不含物业费",
            )["id"],
        )

        response = support.generate(client, comparison["id"], "m10b-generate-002")
        assert response.status_code == 200, response.text
        result = response.json()
        rows = result["rows"]
        labels = [row["condition_label"] for row in rows]
        assert "不含物业费" in labels
        shared = next(
            row
            for row in rows
            if row["dimension"]["item_code"] == "rent_monthly"
            and row["condition_label"] is not None
            and _cell(row, properties[1]["id"])["info_status"] == "no_info"
            and _cell(row, properties[0]["id"])["info_status"] == "confirmed"
        )
        assert shared["condition_label"] in {"含 物业费", "含  物业费"}
        shared_first = _cell(shared, properties[0]["id"])
        shared_second = _cell(shared, properties[1]["id"])
        assert shared_first["info_status"] == "confirmed"
        assert shared_first["match_status"] == "match"
        assert shared_second["info_status"] == "no_info"
        assert shared_second["match_status"] == "undetermined"
        assert shared_second["value_display"] == (
            "同一条件下存在 2 个信息项，无法确定唯一来源"
        )
        assert shared_second["source_item_id"] is None
        assert "candidates" not in shared_second
        assert "condition_labels" not in shared

        no_fee_row = _row(result, "不含物业费")
        assert _cell(no_fee_row, properties[0]["id"])["info_status"] == "no_info"
        no_fee_cell = _cell(no_fee_row, properties[1]["id"])
        assert no_fee_cell["source_item_id"] == no_fee["id"]
        assert no_fee_cell["match_status"] == "mismatch"

    snapshot = _snapshot(result["id"])
    shared_snapshot = next(
        row
        for row in snapshot["rows"]
        if set(row.get("condition_labels", [])) == {"含 物业费", "含  物业费"}
    )
    candidates = _cell(shared_snapshot, properties[1]["id"])["candidates"]
    assert len(candidates) == 2
    assert {row["value_number"] for row in candidates} == {4200, 4700}
    assert {row["source_status"] for row in candidates} == {"available"}
    assert set(shared_snapshot["condition_labels"]) == {"含 物业费", "含  物业费"}


def test_recheck_maps_to_pending_then_difference(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        plan, properties = support.create_plan_with_properties(client)
        comparison = support.create_comparison(
            client, plan["id"], property_ids=[row["id"] for row in properties]
        )
        support.create_requirement(
            client,
            plan["id"],
            {
                "name": "预算",
                "kind": "hard",
                "dimension": "租金",
                "operator": "lte",
                "value_number": 5000,
                "item_code": "rent_monthly",
            },
        )
        item = support.confirm_item(
            client,
            support.create_item(client, properties[0]["id"], value_number=4500)["id"],
        )
        support.confirm_item(
            client,
            support.create_item(client, properties[1]["id"], value_number=4200)["id"],
        )

    with support.db_session() as db:
        detail = items_service.get_item(db, user, uuid.UUID(item["id"]))
        assertion_id = detail.assertions[0].id
        recheck_service.apply_source_revision(
            db,
            user,
            uuid.UUID(item["id"]),
            SourceRevision(
                assertion_id=assertion_id,
                content_num=Decimal("4600"),
                unit="元/月",
                excerpt="租金改为 4600",
            ),
        )
        db.commit()

    with support.api_client(tmp_path, user) as client:
        pending = support.generate(client, comparison["id"], "m10b-generate-003")
        assert pending.status_code == 200, pending.text
        cell = _cell(_row(pending.json(), None), properties[0]["id"])
        assert cell["info_status"] == "pending"
        assert cell["match_status"] == "undetermined"
        assert cell["value_display"].startswith("待复核（参考值：")

    with support.db_session() as db:
        detail = items_service.get_item(db, user, uuid.UUID(item["id"]))
        recheck_service.resolve_recheck(
            db, user, uuid.UUID(item["id"]), "uncertain", detail.version
        )
        db.commit()

    with support.api_client(tmp_path, user) as client:
        difference = support.generate(client, comparison["id"], "m10b-generate-004")
        assert difference.status_code == 200, difference.text
        cell = _cell(_row(difference.json(), None), properties[0]["id"])
        assert cell["info_status"] == "difference"
        assert cell["match_status"] == "undetermined"
        assert cell["value_display"].startswith("待复核（参考值：")


def test_generate_validation_and_ownership(tmp_path: Path):
    owner = support.new_user()
    stranger = support.new_user()
    support.provision_user(owner)
    support.provision_user(stranger)

    with support.api_client(tmp_path, owner) as client:
        plan, properties = support.create_plan_with_properties(
            client, properties=("唯一房源",)
        )
        comparison = support.create_comparison(
            client, plan["id"], property_ids=[properties[0]["id"]]
        )
        missing = client.post(
            f"/api/v1/comparisons/{comparison['id']}/generate",
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert missing.status_code == 422
        assert missing.json()["details"][0]["issue"] == "required"

        short = support.generate(client, comparison["id"], "short")
        assert short.status_code == 422
        assert short.json()["details"][0]["issue"] == "invalid"

        too_few = support.generate(client, comparison["id"], "m10b-generate-short")
        assert too_few.status_code == 422
        assert too_few.json()["details"][0]["issue"] == "min_two"

        no_csrf = client.post(
            f"/api/v1/comparisons/{comparison['id']}/generate",
            headers={"Idempotency-Key": "m10b-generate-nocsrf"},
        )
        assert no_csrf.status_code == 403

    with support.api_client(tmp_path, stranger) as client:
        foreign = support.generate(client, comparison["id"], "m10b-generate-foreign")
        assert foreign.status_code == 404
        assert foreign.json()["code"] == "OVERREACH"
        assert client.get(f"/api/v1/comparisons/{comparison['id']}/results").status_code == 404
