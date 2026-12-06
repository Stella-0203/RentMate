"""CMP-08/09 API read surface and ownership tests."""

import uuid
from pathlib import Path
from time import sleep

import pytest
from sqlalchemy import event, text

from app.modules.comparison import service
from tests import _m10_support as support


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _seed_result(client):
    plan, properties = support.create_plan_with_properties(client)
    comparison = support.create_comparison(
        client, plan["id"], property_ids=[row["id"] for row in properties]
    )
    support.confirm_item(
        client,
        support.create_item(client, properties[0]["id"], value_number=4200)["id"],
    )
    support.confirm_item(
        client,
        support.create_item(client, properties[1]["id"], value_number=4800)["id"],
    )
    response = support.generate(client, comparison["id"], "m10b-results-0001")
    assert response.status_code == 200, response.text
    return comparison, response.json()


def test_cmp08_batches_input_state_and_slices_each_result_snapshot(tmp_path: Path):
    """W3-C D-W3C-03: one input-state read for all results, per-result slices."""
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        plan, properties = support.create_plan_with_properties(
            client, properties=("甲", "乙", "丙")
        )
        comparison = support.create_comparison(
            client, plan["id"], property_ids=[row["id"] for row in properties]
        )
        for row in properties[:2]:
            support.confirm_item(
                client,
                support.create_item(client, row["id"], value_number=4500)["id"],
            )
        first = support.generate(client, comparison["id"], "m10c-batch-first")
        assert first.status_code == 200, first.text
        removed = client.delete(
            f"/api/v1/comparisons/{comparison['id']}/properties/{properties[2]['id']}",
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert removed.status_code == 204, removed.text
        second = support.generate(client, comparison["id"], "m10c-batch-second")
        assert second.status_code == 200, second.text

    with support.db_session() as db:
        statements: list[str] = []

        def record(_conn, _cursor, statement, _parameters, _context, _executemany):
            statements.append(statement)

        bind = db.get_bind()
        event.listen(bind, "before_cursor_execute", record)
        try:
            listing = service.list_results(
                db, user, uuid.UUID(comparison["id"])
            )
        finally:
            event.remove(bind, "before_cursor_execute", record)

    assert len(listing.items) == 2
    assert [item.stale for item in listing.items] == [False, False]
    selects = [
        statement
        for statement in statements
        if statement.lstrip().upper().startswith("SELECT")
    ]
    # get plan, ownership, requirements (2), results, ownership batch, state group.
    assert len(selects) <= 8


def test_cmp09_detail_and_cmp08_list_shapes(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        comparison, result = _seed_result(client)

        detail = client.get(f"/api/v1/results/{result['id']}")
        assert detail.status_code == 200, detail.text
        body = detail.json()
        assert "replayed" not in body
        assert set(body) == {
            "id",
            "comparison_id",
            "created_at",
            "stale",
            "stale_reason",
            "columns",
            "rows",
            "open_issue_count",
        }
        assert body["created_at"].endswith("+08:00")
        assert body["stale"] is False

        listing = client.get(f"/api/v1/comparisons/{comparison['id']}/results")
        assert listing.status_code == 200, listing.text
        assert listing.json()["items"] == [
            {
                "id": result["id"],
                "created_at": result["created_at"],
                "stale": False,
                "stale_reason": [],
            }
        ]

        sleep(0.01)
        second = support.generate(client, comparison["id"], "m10b-results-0002")
        assert second.status_code == 200, second.text
        ordered = client.get(f"/api/v1/comparisons/{comparison['id']}/results").json()
        assert [item["id"] for item in ordered["items"]] == [
            second.json()["id"],
            result["id"],
        ]


def test_results_are_owner_scoped_and_missing_is_404(tmp_path: Path):
    owner = support.new_user()
    stranger = support.new_user()
    support.provision_user(owner)
    support.provision_user(stranger)
    with support.api_client(tmp_path, owner) as client:
        comparison, result = _seed_result(client)

    with support.api_client(tmp_path, stranger) as client:
        assert client.get(f"/api/v1/results/{result['id']}").status_code == 404
        assert (
            client.get(f"/api/v1/comparisons/{comparison['id']}/results").status_code
            == 404
        )
        missing = client.get(f"/api/v1/results/{uuid.uuid4()}")
        assert missing.status_code == 404
        assert missing.json()["code"] == "OVERREACH"


def test_m08_closed_recheck_task_is_not_a_comparison_input(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        comparison, result = _seed_result(client)
        property_id = result["columns"][0]["property_id"]

    with support.db_session() as db:
        material_id = db.execute(
            text(
                """
                INSERT INTO materials
                  (plan_id, title, material_type, origin, content_text, parse_status, uploaded_by)
                SELECT p.plan_id, '合同', 'text', 'upload', '租金 4200', 'parsed', :uid
                FROM properties p WHERE p.id = :pid
                RETURNING id
                """
            ),
            {"uid": user.id, "pid": property_id},
        ).scalar_one()
        db.execute(
            text(
                """
                INSERT INTO verification_tasks
                  (property_id, contract_material_id, created_by, closed_at, closed_reason)
                VALUES (:pid, :mid, :uid, now(), 'user_recheck')
                """
            ),
            {"pid": property_id, "mid": material_id, "uid": user.id},
        )
        db.commit()

    with support.api_client(tmp_path, user) as client:
        detail = client.get(f"/api/v1/results/{result['id']}")
        assert detail.status_code == 200, detail.text
        assert detail.json()["stale"] is False
        assert "text_match" not in str(detail.json())
        assert "verification" not in str(detail.json())
