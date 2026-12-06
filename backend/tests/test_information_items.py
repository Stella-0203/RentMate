"""Information-item state machine. TC-ITEM-01 through TC-ITEM-04."""

import os
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.settings import Settings
from app.db.maintenance import allow_history_maintenance
from app.main import create_app
from app.modules.archive.item_models import (
    DifferenceRecord,
    DifferenceRecordAssertion,
    InformationHistory,
    InformationItem,
    SourceAssertion,
)
from app.modules.archive.items_service import add_material_assertion, confirm_item
from app.modules.archive.models import Material
from app.modules.archive.service import delete_material
from app.modules.identity.schemas import CurrentUser
from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property

_PASSWORD = "demo12345"


def test_confirm_writes_baseline_history_and_bumps_version(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        created = _create(client, property_id, name="押金", value_text="押一付三")
        assert created["confirm_status"] == "pending"
        assert created["baseline_value_text"] is None
        assert created["version"] == 1
        confirmed = _confirm(client, created["id"], created["version"])
        assert confirmed["confirm_status"] == "confirmed"
        assert confirmed["value_text"] == "押一付三"
        assert confirmed["baseline_value_text"] == "押一付三"
        assert confirmed["version"] == 2
        history = _history(client, created["id"])
        assert [row["event_type"] for row in history] == ["created", "confirmed"]
        assert history[1]["actor"] == "user"
        assert history[1]["after_value"]["value_text"] == "押一付三"


def test_modified_confirm_keeps_the_original_excerpt(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        _user_id, _plan_id, property_id = _seed(client)
        created = _create(client, property_id, name="租金", value_text="4500")
        confirmed = _confirm(client, created["id"], created["version"], value_text="4800")
        assert confirmed["value_text"] == "4800"
        assert confirmed["baseline_value_text"] == "4800"
        assert confirmed["confirm_status"] == "confirmed"
        detail = client.get(f"/api/v1/items/{created['id']}")
        assert detail.status_code == 200
        assertion = detail.json()["assertions"][0]
        assert assertion["excerpt"] == "4500"
        assert assertion["source_type"] == "manual"
        assert assertion["is_baseline"] is True
        history = _history(client, created["id"])
        modified = history[-1]
        assert modified["event_type"] == "modified"
        assert modified["before_value"]["value_text"] == "4500"
        assert modified["after_value"]["value_text"] == "4800"
        assert modified["before_value"]["excerpt"] == "4500"
        assert modified["after_value"]["excerpt"] == "4500"


def test_repeat_confirm_with_old_version_is_conflict(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        _user_id, _plan_id, property_id = _seed(client)
        created = _create(client, property_id)
        confirmed = _confirm(client, created["id"], created["version"])
        stale = client.post(
            f"/api/v1/items/{created['id']}/confirm",
            json={"version": created["version"]},
            headers=_csrf(client),
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == "VERSION_CONFLICT"
        same = client.post(
            f"/api/v1/items/{created['id']}/confirm",
            json={"version": confirmed["version"]},
            headers=_csrf(client),
        )
        assert same.status_code == 200
        assert same.json()["version"] == confirmed["version"]
        assert [row["event_type"] for row in _history(client, created["id"])] == ["created", "confirmed"]


def test_exclude_hides_open_difference_until_restore(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        _user_id, _plan_id, property_id = _seed(client)
        created = _create(client, property_id, name="租金", value_text="4500")
        confirmed = _confirm(client, created["id"], created["version"])
        detail = client.get(f"/api/v1/items/{created['id']}").json()
        assertion_id = uuid.UUID(detail["assertions"][0]["id"])
        _open_and_resolved_difference(client, uuid.UUID(created["id"]), assertion_id)
        visible = client.get(f"/api/v1/items/{created['id']}/differences")
        assert visible.status_code == 200
        assert {row["status"] for row in visible.json()["items"]} == {"open", "resolved"}
        assert client.get(f"/api/v1/items/{created['id']}").json()["has_open_difference"] is True
        excluded = _post(client, f"/api/v1/items/{created['id']}/exclude", {"version": confirmed["version"]})
        assert excluded["confirm_status"] == "excluded"
        assert excluded["has_open_difference"] is False
        hidden = client.get(f"/api/v1/items/{created['id']}/differences").json()["items"]
        assert [row["status"] for row in hidden] == ["resolved"]
        with _open(client.app) as session:
            status = session.execute(
                text("SELECT status FROM difference_records WHERE item_id = :id AND resolution_type IS NULL"),
                {"id": created["id"]},
            ).scalar_one()
        assert status == "open"
        restored = _post(client, f"/api/v1/items/{created['id']}/restore", {"version": excluded["version"]})
        assert restored["confirm_status"] == "confirmed"
        assert restored["baseline_value_text"] == "4500"
        assert restored["has_open_difference"] is True
        again = client.get(f"/api/v1/items/{created['id']}/differences").json()["items"]
        assert {row["status"] for row in again} == {"open", "resolved"}


def test_other_plan_cannot_read_or_change_an_item(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        owner_id, _plan_id, property_id = _seed(client)
        created = _create(client, property_id)
        other = _register(client)
        _csrf(client)
        denied = client.get(f"/api/v1/items/{created['id']}")
        assert denied.status_code == 404
        assert denied.json()["code"] == "OVERREACH"
        blocked = client.post(
            f"/api/v1/items/{created['id']}/confirm",
            json={"version": 1},
            headers=_csrf(client),
        )
        assert blocked.status_code == 404
        _login(client, other)
        assert client.get(f"/api/v1/properties/{property_id}/items").status_code == 404
        _login(client, owner_id)
        assert client.get(f"/api/v1/items/{created['id']}").status_code == 200


def test_illegal_exclude_restore_and_repeat_actions(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        _user_id, _plan_id, property_id = _seed(client)
        created = _create(client, property_id)
        pending_restore = client.post(
            f"/api/v1/items/{created['id']}/restore",
            json={"version": created["version"]},
            headers=_csrf(client),
        )
        assert pending_restore.status_code == 409
        assert pending_restore.json()["code"] == "STATE_ILLEGAL"
        excluded = _post(client, f"/api/v1/items/{created['id']}/exclude", {"version": created["version"]})
        assert excluded["confirm_status"] == "excluded"
        again = _post(client, f"/api/v1/items/{created['id']}/exclude", {"version": excluded["version"]})
        assert again["version"] == excluded["version"]
        assert [row["event_type"] for row in _history(client, created["id"])].count("excluded") == 1
        stale = client.post(
            f"/api/v1/items/{created['id']}/exclude",
            json={"version": created["version"]},
            headers=_csrf(client),
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == "VERSION_CONFLICT"
        restored = _post(client, f"/api/v1/items/{created['id']}/restore", {"version": again["version"]})
        repeat = client.post(
            f"/api/v1/items/{created['id']}/restore",
            json={"version": restored["version"]},
            headers=_csrf(client),
        )
        assert repeat.status_code == 409
        assert repeat.json()["code"] == "STATE_ILLEGAL"
        assert [row["event_type"] for row in _history(client, created["id"])].count("restored") == 1
        confirmed = _confirm(client, created["id"], restored["version"])
        with _open(client.app) as session:
            session.execute(
                text("UPDATE information_items SET confirm_status = 'recheck' WHERE id = :id"),
                {"id": created["id"]},
            )
            session.commit()
        illegal = client.post(
            f"/api/v1/items/{created['id']}/exclude",
            json={"version": confirmed["version"]},
            headers=_csrf(client),
        )
        assert illegal.status_code == 409
        assert illegal.json()["code"] == "STATE_ILLEGAL"


def test_history_rows_stay_unchanged_after_later_actions(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        _user_id, _plan_id, property_id = _seed(client)
        created = _create(client, property_id, value_text="原值")
        confirmed = _confirm(client, created["id"], created["version"], value_text="新值")
        first = _history(client, created["id"])[1]
        _post(client, f"/api/v1/items/{created['id']}/exclude", {"version": confirmed["version"]})
        again = _history(client, created["id"])[1]
        assert again == first
        with _open(client.app) as session:
            stored = session.get(InformationHistory, first["id"])
            assert stored is not None
            assert stored.event_type == "modified"
            assert stored.after_value["value_text"] == "新值"


def test_failed_transaction_does_not_confirm(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        created = _create(client, property_id, value_text="原值")
        with _open(client.app) as session:
            try:
                confirm_item(session, _actor(user_id), uuid.UUID(created["id"]), created["version"], None)
                raise RuntimeError("boom")
            except RuntimeError:
                session.rollback()
        body = client.get(f"/api/v1/items/{created['id']}").json()
        assert body["confirm_status"] == "pending"
        assert body["version"] == 1
        assert body["baseline_value_text"] is None
        assert [row["event_type"] for row in _history(client, created["id"])] == ["created"]


def test_locked_version_bump_rejects_the_waiting_confirm(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        _user_id, _plan_id, property_id = _seed(client)
        created = _create(client, property_id, value_text="原值")
        locked = threading.Event()
        item_id = created["id"]

        def hold() -> None:
            with _open(client.app) as session:
                session.execute(
                    text("SELECT id FROM information_items WHERE id = :id FOR UPDATE"),
                    {"id": item_id},
                )
                locked.set()
                threading.Event().wait(0.4)
                session.execute(
                    text("UPDATE information_items SET version = version + 1 WHERE id = :id"),
                    {"id": item_id},
                )
                session.commit()

        worker = threading.Thread(target=hold)
        worker.start()
        assert locked.wait(5)
        response = client.post(
            f"/api/v1/items/{item_id}/confirm",
            json={"version": created["version"]},
            headers=_csrf(client),
        )
        worker.join(5)
        assert response.status_code == 409
        assert response.json()["code"] == "VERSION_CONFLICT"
        body = client.get(f"/api/v1/items/{item_id}").json()
        assert body["confirm_status"] == "pending"
        assert body["version"] == 2


def test_material_delete_clears_excerpt_and_keeps_confirmed_value(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, plan_id, property_id = _seed(client)
        created = _create(client, property_id, value_text="押一付三")
        confirmed = _confirm(client, created["id"], created["version"])
        with _open(client.app) as session:
            material = Material(
                plan_id=plan_id,
                title="note.txt",
                material_type="text",
                origin="upload",
                content_text="原文摘录",
                mime_type="text/plain",
                byte_size=4,
                parse_status="parsed",
                uploaded_by=user_id,
            )
            session.add(material)
            session.flush()
            from app.modules.archive.items_service import add_material_assertion

            add_material_assertion(
                session,
                _actor(user_id),
                uuid.UUID(created["id"]),
                material.id,
                "原文摘录",
                content_text="原文摘录",
            )
            session.commit()
            material_id = material.id
        removed = client.delete(f"/api/v1/materials/{material_id}", headers=_csrf(client))
        assert removed.status_code == 204
        detail = client.get(f"/api/v1/items/{created['id']}").json()
        assert detail["confirm_status"] == "confirmed"
        assert detail["value_text"] == "押一付三"
        assert detail["baseline_value_text"] == "押一付三"
        assert detail["version"] == confirmed["version"]
        assert detail["source_status"] == "partial_deleted"
        material_assertion = next(row for row in detail["assertions"] if row["source_type"] == "material")
        manual_assertion = next(row for row in detail["assertions"] if row["source_type"] == "manual")
        assert material_assertion["source_status"] == "deleted"
        assert material_assertion["excerpt"] is None
        assert manual_assertion["excerpt"] == "押一付三"
        assert "source_deleted" in [row["event_type"] for row in _history(client, created["id"])]


def test_exclusive_pending_candidate_is_cleared_and_history_stays(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, plan_id, property_id = _seed(client)
        with _open(client.app) as session:
            material = _stored_material(session, plan_id, user_id, "only.txt")
            item = _stored_item(
                session,
                property_id,
                value_text="4500",
                unit="元/月",
                condition_label="可短租",
            )
            assertion = add_material_assertion(
                session, _actor(user_id), item.id, material.id, "租金 4500", content_text="4500"
            )
            prior = InformationHistory(
                item_id=item.id,
                event_type="created",
                actor_user_id=user_id,
                actor_type="user",
                after_value={"value_text": "4500"},
                after_status="pending",
                created_at=datetime.now(timezone.utc),
            )
            session.add(prior)
            session.commit()
            material_id, item_id, prior_id, assertion_id = material.id, item.id, prior.id, assertion.id
        impact = client.get(f"/api/v1/materials/{material_id}/impact").json()
        assert impact["affected_items"] == {"will_clear": 1, "will_keep": 0}
        assert impact["will_clear_assertions"] == 1
        removed = client.delete(f"/api/v1/materials/{material_id}", headers=_csrf(client))
        assert removed.status_code == 204
        detail = client.get(f"/api/v1/items/{item_id}").json()
        assert detail["confirm_status"] == "pending"
        assert detail["value_text"] is None
        assert detail["value_unit"] is None
        assert detail["condition_label"] == "可短租"
        assert detail["baseline_value_text"] is None
        assert detail["version"] == 2
        assert detail["source_status"] == "unavailable"
        assert detail["assertions"][0]["source_status"] == "deleted"
        assert detail["assertions"][0]["excerpt"] is None
        with _open(client.app) as session:
            stored_prior = session.get(InformationHistory, prior_id)
            assert stored_prior is not None
            assert stored_prior.after_value == {"value_text": "4500"}
            assert session.get(InformationItem, item_id) is not None
            stored_assertion = session.get(SourceAssertion, assertion_id)
            assert stored_assertion is not None
            assert stored_assertion.content_text == "4500"
        events = [row["event_type"] for row in _history(client, str(item_id))]
        assert events[0] == "created"
        assert events.count("source_deleted") == 2


def test_shared_pending_candidate_survives_one_material_delete(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, plan_id, property_id = _seed(client)
        with _open(client.app) as session:
            first = _stored_material(session, plan_id, user_id, "a.txt")
            item = _stored_item(session, property_id, value_text="押一付三")
            add_material_assertion(session, _actor(user_id), item.id, first.id, "押一付三", content_text="押一付三")
            session.commit()
            first_id, item_id = first.id, item.id
        early = client.get(f"/api/v1/materials/{first_id}/impact").json()
        assert early["affected_items"]["will_clear"] == 1
        with _open(client.app) as session:
            second = _stored_material(session, plan_id, user_id, "b.txt")
            kept = add_material_assertion(
                session, _actor(user_id), item_id, second.id, "押一付三", content_text="押一付三"
            )
            session.commit()
            second_id, kept_id = second.id, kept.id
        later = client.get(f"/api/v1/materials/{first_id}/impact").json()
        assert later["affected_items"] == {"will_clear": 0, "will_keep": 1}
        assert later["will_clear_assertions"] == 1
        removed = client.delete(f"/api/v1/materials/{first_id}", headers=_csrf(client))
        assert removed.status_code == 204
        detail = client.get(f"/api/v1/items/{item_id}").json()
        assert detail["confirm_status"] == "pending"
        assert detail["value_text"] == "押一付三"
        assert detail["version"] == 1
        statuses = {row["id"]: row["source_status"] for row in detail["assertions"]}
        assert statuses[str(kept_id)] == "available"
        assert "deleted" in statuses.values()
        with _open(client.app) as session:
            stored = session.get(SourceAssertion, kept_id)
            assert stored is not None
            assert stored.material_id == second_id
            assert stored.excerpt == "押一付三"


def test_only_assertions_from_the_deleted_material_are_retired(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, plan_id, property_id = _seed(client)
        with _open(client.app) as session:
            first = _stored_material(session, plan_id, user_id, "a.txt")
            second = _stored_material(session, plan_id, user_id, "b.txt")
            item = _stored_item(session, property_id, value_num=Decimal("4500.0000"))
            first_a = add_material_assertion(session, _actor(user_id), item.id, first.id, "4500", content_text="4500")
            first_b = add_material_assertion(session, _actor(user_id), item.id, first.id, "4500 元", content_text="4500")
            other = add_material_assertion(session, _actor(user_id), item.id, second.id, "4500", content_text="4500")
            session.commit()
            first_id = first.id
            ids = (first_a.id, first_b.id, other.id)
            item_id = item.id
        impact = client.get(f"/api/v1/materials/{first_id}/impact").json()
        assert impact["affected_items"] == {"will_clear": 0, "will_keep": 1}
        assert impact["will_clear_assertions"] == 2
        removed = client.delete(f"/api/v1/materials/{first_id}", headers=_csrf(client))
        assert removed.status_code == 204
        detail = client.get(f"/api/v1/items/{item_id}").json()
        assert detail["value_number"] == 4500
        by_id = {row["id"]: row for row in detail["assertions"]}
        assert by_id[str(ids[0])]["source_status"] == "deleted"
        assert by_id[str(ids[1])]["source_status"] == "deleted"
        assert by_id[str(ids[2])]["source_status"] == "available"
        assert by_id[str(ids[2])]["excerpt"] == "4500"


def test_confirmed_recheck_and_excluded_values_stay_after_material_delete(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, plan_id, property_id = _seed(client)
        with _open(client.app) as session:
            material = _stored_material(session, plan_id, user_id, "source.txt")
            confirmed = _stored_item(session, property_id, name="已确认", value_text="押一付三")
            confirmed_baseline = _baseline(session, user_id, confirmed, "押一付三")
            recheck = _stored_item(session, property_id, name="待复核", value_text="4500", unit="元/月")
            recheck_baseline = _baseline(session, user_id, recheck, "4500")
            recheck.confirm_status = "recheck"
            excluded = _stored_item(session, property_id, name="已排除", value_text="可养猫")
            excluded_baseline = _baseline(session, user_id, excluded, "可养猫")
            excluded.confirm_status = "excluded"
            excluded.status_before_exclusion = "confirmed"
            excluded.excluded_at = datetime.now(timezone.utc)
            pending_excluded = _stored_item(
                session,
                property_id,
                name="排除前未确认",
                value_text="近地铁",
                confirm_status="excluded",
                status_before_exclusion="pending",
            )
            pending_excluded.excluded_at = datetime.now(timezone.utc)
            for item in (confirmed, recheck, excluded, pending_excluded):
                add_material_assertion(
                    session, _actor(user_id), item.id, material.id, item.value_text or "", content_text=item.value_text
                )
            opened = DifferenceRecord(item_id=confirmed.id, status="open")
            session.add(opened)
            session.commit()
            material_id = material.id
            ids = {
                "confirmed": confirmed.id,
                "recheck": recheck.id,
                "excluded": excluded.id,
                "pending_excluded": pending_excluded.id,
                "difference": opened.id,
                "baselines": (confirmed_baseline.id, recheck_baseline.id, excluded_baseline.id),
            }
        impact = client.get(f"/api/v1/materials/{material_id}/impact").json()
        assert impact["affected_items"] == {"will_clear": 0, "will_keep": 4}
        assert impact["will_clear_assertions"] == 4
        removed = client.delete(f"/api/v1/materials/{material_id}", headers=_csrf(client))
        assert removed.status_code == 204
        confirmed_body = client.get(f"/api/v1/items/{ids['confirmed']}").json()
        recheck_body = client.get(f"/api/v1/items/{ids['recheck']}").json()
        excluded_body = client.get(f"/api/v1/items/{ids['excluded']}").json()
        pending_excluded_body = client.get(f"/api/v1/items/{ids['pending_excluded']}").json()
        assert confirmed_body["confirm_status"] == "confirmed"
        assert confirmed_body["value_text"] == "押一付三"
        assert confirmed_body["baseline_value_text"] == "押一付三"
        assert confirmed_body["version"] == 1
        assert recheck_body["confirm_status"] == "recheck"
        assert recheck_body["value_text"] == "4500"
        assert recheck_body["value_unit"] == "元/月"
        assert recheck_body["baseline_value_text"] == "4500"
        assert excluded_body["confirm_status"] == "excluded"
        assert excluded_body["value_text"] == "可养猫"
        assert excluded_body["baseline_value_text"] == "可养猫"
        assert pending_excluded_body["confirm_status"] == "excluded"
        assert pending_excluded_body["value_text"] == "近地铁"
        assert pending_excluded_body["baseline_value_text"] is None
        with _open(client.app) as session:
            difference = session.get(DifferenceRecord, ids["difference"])
            assert difference is not None
            assert difference.status == "open"
            stored_confirmed = session.get(InformationItem, ids["confirmed"])
            stored_recheck = session.get(InformationItem, ids["recheck"])
            stored_excluded = session.get(InformationItem, ids["excluded"])
            stored_pending_excluded = session.get(InformationItem, ids["pending_excluded"])
            assert stored_confirmed is not None and stored_confirmed.baseline_assertion_id == ids["baselines"][0]
            assert stored_recheck is not None and stored_recheck.baseline_assertion_id == ids["baselines"][1]
            assert stored_excluded is not None and stored_excluded.baseline_assertion_id == ids["baselines"][2]
            assert stored_pending_excluded is not None
            assert stored_pending_excluded.baseline_assertion_id is None
            assert stored_pending_excluded.value_text == "近地铁"


def test_failed_material_delete_rolls_back_the_candidate_clear(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, plan_id, property_id = _seed(client)
        with _open(client.app) as session:
            material = _stored_material(session, plan_id, user_id, "rollback.txt")
            item = _stored_item(session, property_id, value_text="4500", unit="元/月")
            assertion = add_material_assertion(
                session, _actor(user_id), item.id, material.id, "4500", content_text="4500"
            )
            session.commit()
            material_id, item_id, assertion_id = material.id, item.id, assertion.id
        with _open(client.app) as session:
            assert delete_material(session, _actor(user_id), material_id) == "first"
            session.rollback()
        with _open(client.app) as session:
            stored_material = session.get(Material, material_id)
            stored_item = session.get(InformationItem, item_id)
            stored_assertion = session.get(SourceAssertion, assertion_id)
            assert stored_material is not None and stored_material.deleted_at is None
            assert stored_item is not None
            assert stored_item.value_text == "4500"
            assert stored_item.unit == "元/月"
            assert stored_item.version == 1
            assert stored_assertion is not None
            assert stored_assertion.source_status == "available"
            assert stored_assertion.excerpt == "4500"
            jobs = session.execute(
                text(
                    """
                    SELECT id FROM agent_jobs
                    WHERE target_id = :material_id AND task_type = 'cleanup_material_file'
                    """
                ),
                {"material_id": material_id},
            ).all()
            assert jobs == []


def test_repeat_material_delete_does_not_enqueue_another_cleanup(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, plan_id, property_id = _seed(client)
        with _open(client.app) as session:
            material = _stored_material(session, plan_id, user_id, "once.txt")
            item = _stored_item(session, property_id, value_text="4500")
            add_material_assertion(session, _actor(user_id), item.id, material.id, "4500", content_text="4500")
            session.commit()
            material_id, item_id = material.id, item.id
        headers = _csrf(client)
        first = client.delete(f"/api/v1/materials/{material_id}", headers=headers)
        second = client.delete(f"/api/v1/materials/{material_id}", headers=headers)
        assert first.status_code == 204
        assert second.status_code == 204
        detail = client.get(f"/api/v1/items/{item_id}").json()
        assert detail["value_text"] is None
        assert detail["version"] == 2
        history = _history(client, str(item_id))
        assert [row["event_type"] for row in history].count("source_deleted") == 2
        with _open(client.app) as session:
            jobs = session.execute(
                text(
                    """
                    SELECT id FROM agent_jobs
                    WHERE target_id = :material_id AND task_type = 'cleanup_material_file'
                    """
                ),
                {"material_id": material_id},
            ).all()
            assert len(jobs) == 1
        repeat_impact = client.get(f"/api/v1/materials/{material_id}/impact").json()
        assert repeat_impact["affected_items"] == {"will_clear": 0, "will_keep": 0}
        assert repeat_impact["will_clear_assertions"] == 0


def test_validation_csrf_and_auth(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        missing = client.post(
            f"/api/v1/properties/{property_id}/items",
            json={"name": "租金", "category": "费用", "nature": "费用信息", "value_type": "text"},
        )
        assert missing.status_code == 403
        assert missing.json()["code"] == "CSRF_INVALID"
        both = client.post(
            f"/api/v1/properties/{property_id}/items",
            json={
                "name": "租金",
                "category": "费用",
                "nature": "费用信息",
                "value_type": "number",
                "value_text": "4500",
                "value_number": 4500,
            },
            headers=_csrf(client),
        )
        assert both.status_code == 422
        assert both.json()["code"] == "VALIDATION_FAILED"
        boolean = client.post(
            f"/api/v1/properties/{property_id}/items",
            json={"name": "可养宠物", "category": "其他", "nature": "客观属性", "value_type": "boolean"},
            headers=_csrf(client),
        )
        assert boolean.status_code == 422
        client.cookies.clear()
        assert client.get(f"/api/v1/properties/{property_id}/items").status_code == 401
        _login(client, user_id)
        listed = client.get(f"/api/v1/properties/{property_id}/items?confirm_status=nope")
        assert listed.status_code == 422
        created = _create(client, property_id, value_type="enum", value_text="月付")
        assert created["value_type"] == "text"
        assert created["value_text"] == "月付"
        assert user_id


def test_openapi_adds_resolve_and_recheck(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            _env_file=None,
            database_url="postgresql+psycopg://rentmate:change-me@127.0.0.1:1/rentmate",
            storage_dir=str(tmp_path / "uploads"),
            llm_enabled=False,
        )
    )
    paths = app.openapi()["paths"]
    assert "/api/v1/items/{iid}/recheck" in paths
    assert "/api/v1/differences/{did}/resolve" in paths
    confirm = paths["/api/v1/items/{iid}/confirm"]["post"]
    schema = confirm["requestBody"]["content"]["application/json"]["schema"]
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        schema = app.openapi()["components"]["schemas"][name]
    assert "version" in schema["required"]


def _stored_material(session: Session, plan_id: uuid.UUID, user_id: uuid.UUID, title: str) -> Material:
    row = Material(
        plan_id=plan_id,
        title=title,
        material_type="text",
        origin="upload",
        content_text=title,
        mime_type="text/plain",
        byte_size=len(title.encode()),
        parse_status="parsed",
        uploaded_by=user_id,
    )
    session.add(row)
    session.flush()
    return row


def _stored_item(session: Session, property_id: uuid.UUID, **values: object) -> InformationItem:
    now = datetime.now(timezone.utc)
    item = InformationItem(
        property_id=property_id,
        name=str(values.get("name", "租金")),
        category="费用",
        nature="费用信息",
        unit=values.get("unit") if isinstance(values.get("unit"), str) else None,
        condition_label=values.get("condition_label") if isinstance(values.get("condition_label"), str) else None,
        value_text=values.get("value_text") if isinstance(values.get("value_text"), str) else None,
        value_num=values.get("value_num") if isinstance(values.get("value_num"), Decimal) else None,
        confirm_status=str(values.get("confirm_status", "pending")),
        status_before_exclusion=(
            values.get("status_before_exclusion") if isinstance(values.get("status_before_exclusion"), str) else None
        ),
        version=1,
        created_at=now,
        updated_at=now,
    )
    session.add(item)
    session.flush()
    return item


def _baseline(session: Session, user_id: uuid.UUID, item: InformationItem, text_value: str) -> SourceAssertion:
    now = datetime.now(timezone.utc)
    row = SourceAssertion(
        item_id=item.id,
        source_type="manual",
        excerpt=text_value,
        content_text=text_value,
        source_status="available",
        asserted_at=now,
        asserted_by=user_id,
        created_at=now,
    )
    session.add(row)
    session.flush()
    item.baseline_assertion_id = row.id
    item.baseline_value_text = text_value
    item.confirm_status = "confirmed"
    item.confirmed_at = now
    session.flush()
    return row


def _create(client: TestClient, property_id: uuid.UUID, **overrides: object) -> dict:
    body = {
        "name": "租金",
        "category": "费用",
        "nature": "费用信息",
        "value_type": "text",
        "value_text": "4500",
    }
    body.update(overrides)
    response = client.post(f"/api/v1/properties/{property_id}/items", json=body, headers=_csrf(client))
    assert response.status_code == 201, response.text
    return response.json()


def _confirm(client: TestClient, item_id: str, version: int, **value: object) -> dict:
    payload: dict[str, object] = {"version": version}
    if value:
        payload["value"] = value
    return _post(client, f"/api/v1/items/{item_id}/confirm", payload)


def _post(client: TestClient, path: str, payload: dict) -> dict:
    response = client.post(path, json=payload, headers=_csrf(client))
    assert response.status_code == 200, response.text
    return response.json()


def _history(client: TestClient, item_id: str) -> list[dict]:
    response = client.get(f"/api/v1/items/{item_id}/history")
    assert response.status_code == 200
    return response.json()["items"]


def _open_and_resolved_difference(client: TestClient, item_id: uuid.UUID, assertion_id: uuid.UUID) -> None:
    with _open(client.app) as session:
        opened = DifferenceRecord(item_id=item_id, status="open")
        session.add(opened)
        session.flush()
        session.add(
            DifferenceRecordAssertion(
                difference_id=opened.id,
                item_id=item_id,
                assertion_id=assertion_id,
                role="challenger",
            )
        )
        session.add(
            DifferenceRecord(
                item_id=item_id,
                status="resolved",
                resolution_type="keep_baseline",
                resolved_at=datetime.now(timezone.utc),
            )
        )
        session.commit()


def _seed(client: TestClient) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    user_id = _register(client)
    _csrf(client)
    with _open(client.app) as session:
        plan = RentalPlan(user_id=user_id, name="plan")
        session.add(plan)
        session.flush()
        prop = Property(plan_id=plan.id, name="room")
        session.add(prop)
        session.commit()
        return user_id, plan.id, prop.id


def _register(client: TestClient) -> uuid.UUID:
    email = f"m05-{uuid.uuid4().hex}@example.com"
    response = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": _PASSWORD, "display_name": "Stella"},
    )
    assert response.status_code == 200, response.text
    client.emails = getattr(client, "emails", {})
    client.emails[response.json()["id"]] = email
    return uuid.UUID(response.json()["id"])


def _login(client: TestClient, user_id: uuid.UUID) -> None:
    email = client.emails[str(user_id)]
    response = client.post("/api/v1/auth/login", json={"email": email, "password": _PASSWORD})
    assert response.status_code == 200, response.text


def _csrf(client: TestClient) -> dict[str, str]:
    token = client.cookies.get("csrf_token")
    assert token
    return {"x-csrf-token": token}


def _actor(user_id: uuid.UUID) -> CurrentUser:
    return CurrentUser(
        id=user_id,
        email="m05@example.com",
        display_name="Stella",
        role="user",
        created_at=datetime.now(timezone.utc),
    )


@contextmanager
def _api(tmp_path: Path) -> Iterator[TestClient]:
    application = create_app(
        Settings(
            _env_file=None,
            database_url=os.environ["DATABASE_URL"],
            storage_dir=str(tmp_path / "uploads"),
            llm_enabled=False,
            allow_register=True,
            cookie_secure=False,
            session_absolute_ttl_seconds=None,
            session_idle_ttl_seconds=None,
        )
    )
    with TestClient(application, headers={"Origin": "http://testserver"}) as client:
        client.app = application
        try:
            yield client
        finally:
            with _open(application) as session:
                _purge(session)
                session.commit()


@contextmanager
def _open(app) -> Iterator[Session]:
    session = app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


def _purge(session: Session) -> None:
    users = "SELECT id FROM users WHERE email ILIKE 'm05-%@example.com'"
    if session.execute(text("SELECT to_regclass('public.information_items')")).scalar() is None:
        _purge_accounts(session, users)
        return
    allow_history_maintenance(session)
    session.execute(
        text(
            f"""
            DELETE FROM difference_record_assertions
            WHERE item_id IN (
                SELECT id FROM information_items
                WHERE property_id IN (
                    SELECT id FROM properties WHERE plan_id IN (
                        SELECT id FROM rental_plans WHERE user_id IN ({users})
                    )
                )
            )
            """
        )
    )
    session.execute(
        text(
            f"""
            DELETE FROM information_history
            WHERE item_id IN (
                SELECT id FROM information_items
                WHERE property_id IN (
                    SELECT id FROM properties WHERE plan_id IN (
                        SELECT id FROM rental_plans WHERE user_id IN ({users})
                    )
                )
            )
            """
        )
    )
    session.execute(
        text(
            f"""
            DELETE FROM difference_records
            WHERE item_id IN (
                SELECT id FROM information_items
                WHERE property_id IN (
                    SELECT id FROM properties WHERE plan_id IN (
                        SELECT id FROM rental_plans WHERE user_id IN ({users})
                    )
                )
            )
            """
        )
    )
    session.execute(
        text(
            f"""
            UPDATE source_assertions
            SET revision_of = NULL, superseded_by = NULL
            WHERE item_id IN (
                SELECT id FROM information_items
                WHERE property_id IN (
                    SELECT id FROM properties WHERE plan_id IN (
                        SELECT id FROM rental_plans WHERE user_id IN ({users})
                    )
                )
            )
            OR asserted_by IN ({users})
            """
        )
    )
    session.execute(
        text(
            f"""
            DELETE FROM source_assertions
            WHERE item_id IN (
                SELECT id FROM information_items
                WHERE property_id IN (
                    SELECT id FROM properties WHERE plan_id IN (
                        SELECT id FROM rental_plans WHERE user_id IN ({users})
                    )
                )
            )
            OR asserted_by IN ({users})
            """
        )
    )
    session.execute(
        text(
            f"""
            DELETE FROM information_items
            WHERE property_id IN (
                SELECT id FROM properties WHERE plan_id IN (
                    SELECT id FROM rental_plans WHERE user_id IN ({users})
                )
            )
            """
        )
    )
    _purge_accounts(session, users)


def _purge_accounts(session: Session, users: str) -> None:
    session.execute(text(f"DELETE FROM agent_jobs WHERE user_id IN ({users})"))
    session.execute(text(f"DELETE FROM material_links WHERE linked_by IN ({users})"))
    session.execute(
        text(
            "DELETE FROM materials WHERE uploaded_by IN ("
            + users
            + ") OR plan_id IN (SELECT id FROM rental_plans WHERE user_id IN ("
            + users
            + "))"
        )
    )
    session.execute(text(f"DELETE FROM properties WHERE plan_id IN (SELECT id FROM rental_plans WHERE user_id IN ({users}))"))
    session.execute(text(f"DELETE FROM rental_plans WHERE user_id IN ({users})"))
    session.execute(text(f"DELETE FROM user_sessions WHERE user_id IN ({users})"))
    session.execute(text("DELETE FROM users WHERE email ILIKE 'm05-%@example.com'"))
