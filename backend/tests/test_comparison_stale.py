"""P-4 stale matrix on real PostgreSQL rows."""

import uuid
from decimal import Decimal
from pathlib import Path
from threading import Event, Thread

import pytest
from sqlalchemy import text

from app.modules.archive import difference_service, items_service
from app.modules.archive.difference_service import ChallengeStatement
from app.modules.archive.item_schemas import ItemCreate
from app.modules.archive.models import Material
from app.modules.comparison import service
from app.modules.comparison import snapshot as snapshot_builder
from tests import _m10_support as support


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _seed(client):
    plan, properties = support.create_plan_with_properties(client)
    comparison = support.create_comparison(
        client, plan["id"], property_ids=[row["id"] for row in properties]
    )
    requirement = support.create_requirement(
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
    first = support.confirm_item(
        client,
        support.create_item(client, properties[0]["id"], value_number=4200)["id"],
    )
    second = support.confirm_item(
        client,
        support.create_item(client, properties[1]["id"], value_number=4800)["id"],
    )
    return plan, properties, comparison, requirement, first, second


def _detail(client, result_id: str) -> dict:
    response = client.get(f"/api/v1/results/{result_id}")
    assert response.status_code == 200, response.text
    return response.json()


def _snapshot(result_id: str) -> dict:
    with support.db_session() as db:
        return db.execute(
            text("SELECT snapshot FROM comparison_results WHERE id = :id"),
            {"id": result_id},
        ).scalar_one()


def _patch_dimensions(client, comparison_id: str):
    return client.patch(
        f"/api/v1/comparisons/{comparison_id}",
        json={
            "dimensions": [
                {
                    "name": "租金",
                    "item_code": "rent_monthly",
                    "source": "default",
                    "sort_order": 1,
                }
            ]
        },
        headers=support.csrf_headers(),
        cookies=support.csrf_cookies(),
    )


def test_requirement_item_dimension_stale_and_property_changes_are_not_stale(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        plan, properties, comparison, requirement, _first, _second = _seed(client)
        initial = support.generate(client, comparison["id"], "m10b-stale-0001")
        assert initial.status_code == 200, initial.text
        result_id = initial.json()["id"]
        assert _detail(client, result_id)["stale"] is False

        patched = client.patch(
            f"/api/v1/requirements/{requirement['id']}",
            json={"value_number": 4300},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert patched.status_code == 200, patched.text
        stale = _detail(client, result_id)
        assert stale["stale"] is True
        assert stale["stale_reason"] == ["requirement_changed"]

        after_requirement = support.generate(
            client, comparison["id"], "m10b-stale-0002"
        ).json()
        assert after_requirement["stale"] is False
        support.create_item(client, properties[0]["id"], value_number=4100)
        stale_item = _detail(client, after_requirement["id"])
        assert stale_item["stale_reason"] == ["item_changed"]

        after_item = support.generate(
            client, comparison["id"], "m10b-stale-0003"
        ).json()
        assert after_item["stale"] is False
        dimensions = _patch_dimensions(client, comparison["id"])
        assert dimensions.status_code == 200, dimensions.text
        stale_dimension = _detail(client, after_item["id"])
        assert stale_dimension["stale_reason"] == ["dimension_changed"]

        after_dimension = support.generate(
            client, comparison["id"], "m10b-stale-0004"
        ).json()
        assert after_dimension["stale"] is False
        third = client.post(
            f"/api/v1/plans/{plan['id']}/properties",
            json={"name": "新增房源"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert third.status_code == 201, third.text
        added = client.post(
            f"/api/v1/comparisons/{comparison['id']}/properties",
            json={"property_id": third.json()["id"]},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert added.status_code == 200, added.text
        # Historical columns stay the two old properties; adding/removing a
        # comparison participant is not a stale input.
        assert _detail(client, after_dimension["id"])["stale"] is False

        removed = client.delete(
            f"/api/v1/comparisons/{comparison['id']}/properties/{third.json()['id']}",
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert removed.status_code == 204, removed.text
        assert _detail(client, after_dimension["id"])["stale"] is False


def test_difference_open_and_resolve_are_item_stale(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        _plan, _properties, comparison, _requirement, first, _second = _seed(client)
        initial = support.generate(client, comparison["id"], "m10b-stale-diff-1").json()
        assert initial["stale"] is False

        with support.db_session() as db:
            conflict = difference_service.register_conflict(
                db,
                user,
                uuid.UUID(first["id"]),
                ChallengeStatement(
                    excerpt="租金 4800 元/月",
                    source_type="manual",
                    content_num=Decimal("4800"),
                    unit="元/月",
                ),
            )
            db.commit()
            difference_id = conflict.difference_id

        stale = _detail(client, initial["id"])
        assert stale["stale_reason"] == ["item_changed"]

        opened = support.generate(client, comparison["id"], "m10b-stale-diff-2").json()
        opened_cell = next(
            cell
            for row in opened["rows"]
            if row["dimension"]["item_code"] == "rent_monthly"
            for cell in row["cells"]
            if cell["property_id"] == first["property_id"]
        )
        assert opened_cell["info_status"] == "difference"
        assert opened_cell["value_display"] == "存在待处理差异"
        assert opened_cell["match_status"] == "undetermined"

        with support.db_session() as db:
            detail = items_service.get_item(db, user, uuid.UUID(first["id"]))
            difference_service.resolve_difference(
                db, user, difference_id, "keep", detail.version
            )
            db.commit()

        assert _detail(client, opened["id"])["stale_reason"] == ["item_changed"]
        closed = support.generate(client, comparison["id"], "m10b-stale-diff-3").json()
        closed_cell = next(
            cell
            for row in closed["rows"]
            if row["dimension"]["item_code"] == "rent_monthly"
            for cell in row["cells"]
            if cell["property_id"] == first["property_id"]
        )
        assert closed_cell["info_status"] == "confirmed"
        assert closed_cell["match_status"] == "match"


def test_same_value_evidence_is_not_stale_and_source_deletion_is(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        plan, _properties, comparison, _requirement, first, _second = _seed(client)
        initial = support.generate(client, comparison["id"], "m10b-stale-src-1").json()
        assert initial["stale"] is False

        with support.db_session() as db:
            material = Material(
                plan_id=uuid.UUID(plan["id"]),
                title="补充证据",
                material_type="text",
                origin="upload",
                content_text="租金 4200 元/月",
                parse_status="parsed",
                uploaded_by=user.id,
            )
            db.add(material)
            db.flush()
            items_service.add_material_assertion(
                db,
                user,
                uuid.UUID(first["id"]),
                material.id,
                "租金 4200 元/月",
                content_num=Decimal("4200"),
            )
            db.commit()
            material_id = material.id

        assert _detail(client, initial["id"])["stale"] is False

        with support.db_session() as db:
            items_service.retire_material_sources(db, material_id, user.id)
            db.commit()

        stale = _detail(client, initial["id"])
        assert stale["stale"] is True
        assert stale["stale_reason"] == ["item_changed"]


def test_stale_reasons_order_and_history_snapshot_is_immutable(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        plan, properties, comparison, requirement, first, _second = _seed(client)
        initial = support.generate(client, comparison["id"], "m10b-stale-order-1").json()
        before = _snapshot(initial["id"])

        client.patch(
            f"/api/v1/requirements/{requirement['id']}",
            json={"value_number": 4100},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        support.create_item(client, properties[0]["id"], value_number=4000)
        assert _patch_dimensions(client, comparison["id"]).status_code == 200

        detail = _detail(client, initial["id"])
        assert detail["stale_reason"] == [
            "requirement_changed",
            "item_changed",
            "dimension_changed",
        ]
        assert _snapshot(initial["id"]) == before

        second = support.generate(client, comparison["id"], "m10b-stale-order-2").json()
        assert second["stale"] is False
        assert _snapshot(initial["id"]) == before
        listing = client.get(f"/api/v1/comparisons/{comparison['id']}/results").json()
        assert len(listing["items"]) == 2
        assert {item["id"] for item in listing["items"]} == {initial["id"], second["id"]}
        by_id = {item["id"]: item for item in listing["items"]}
        assert by_id[initial["id"]]["stale"] is True
        assert by_id[second["id"]]["stale"] is False


def test_input_change_during_generation_is_visible_at_read_time(
    tmp_path: Path, monkeypatch
):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        _plan, properties, comparison, _requirement, _first, _second = _seed(client)

    entered = Event()
    release = Event()
    original = snapshot_builder.build_snapshot

    def paused(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(snapshot_builder, "build_snapshot", paused)
    holder: dict = {}
    failure: list[BaseException] = []

    def generate_in_thread():
        try:
            with support.db_session() as db:
                holder["dto"] = service.generate(
                    db, user, uuid.UUID(comparison["id"]), "m10b-input-during"
                )
                db.commit()
        except BaseException as exc:  # pragma: no cover - surfaced below
            failure.append(exc)

    thread = Thread(target=generate_in_thread)
    thread.start()
    try:
        assert entered.wait(10)
        with support.db_session() as db:
            items_service.create_manual_item(
                db,
                user,
                uuid.UUID(properties[0]["id"]),
                ItemCreate(
                    item_code="rent_monthly",
                    name="租金",
                    category="费用",
                    nature="费用信息",
                    value_type="number",
                    value_number=Decimal("4100"),
                    value_unit="元/月",
                ),
            )
            db.commit()
    finally:
        release.set()
        thread.join(10)
    assert not thread.is_alive()
    assert not failure
    assert holder["dto"].replayed is False
    assert holder["dto"].stale is True
    assert holder["dto"].stale_reason == ["item_changed"]

    with support.db_session() as db:
        detail = service.get_result(db, user, holder["dto"].id)
    assert detail.stale is True
    assert detail.stale_reason == ["item_changed"]
    snapshot = _snapshot(str(holder["dto"].id))
    assert snapshot["rows"][0]["cells"][0]["info_status"] in {
        "confirmed",
        "no_info",
        "pending",
    }
    # The new pending item is not in the old snapshot; read-time stale reports it.
    assert snapshot["input_state"]["items"][properties[0]["id"]]["count"] == 1
