"""Difference registration and resolve. TC-DIFF-01 through TC-DIFF-03."""

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from threading import Barrier, Thread

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.modules.archive.difference_service import (
    ChallengeStatement,
    _open_difference,
    column_values_conflict,
    register_conflict,
    resolve_difference,
)
from app.modules.archive.item_models import (
    DifferenceRecord,
    DifferenceRecordAssertion,
    InformationHistory,
    InformationItem,
    SourceAssertion,
)
from app.modules.archive.models import Material
from app.modules.archive.item_repo import lock_open_difference
from app.modules.archive.items_service import add_material_assertion, comparison_input_state
from app.modules.archive.service import delete_material
from app.shared.errors import AppError
from tests.test_information_items import (
    _actor,
    _api,
    _confirm,
    _create,
    _csrf,
    _history,
    _login,
    _open,
    _post,
    _seed,
    _stored_item,
    _stored_material,
)


def test_new_statement_opens_one_difference_without_changing_the_value(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        created = _create(client, property_id, value_text="4500", value_unit="元/月")
        confirmed = _confirm(client, created["id"], created["version"])
        opened = _register(client, user_id, created["id"], "合同写 4800", "4800", "元/月")
        assert opened.created is True
        assert opened.item.value_text == "4500"
        assert opened.item.baseline_value_text == "4500"
        assert opened.item.value_unit == "元/月"
        assert opened.item.confirm_status == "confirmed"
        assert opened.item.version == confirmed["version"]
        body = client.get(f"/api/v1/items/{created['id']}").json()
        assert body["has_open_difference"] is True
        roles = _roles(client, uuid.UUID(created["id"]))
        assert roles[opened.assertion_id] == "challenger"
        baseline_id = uuid.UUID(client.get(f"/api/v1/items/{created['id']}").json()["assertions"][0]["id"])
        assert roles[baseline_id] == "baseline"
        assert [row["event_type"] for row in _history(client, created["id"])][-1] == "difference_opened"


def test_difference_open_bumps_item_updated_at_for_comparison(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        created = _create(client, property_id, value_text="4500")
        _confirm(client, created["id"], created["version"])
        with _open(client.app) as session:
            before = session.get(InformationItem, uuid.UUID(created["id"])).updated_at

        _register(client, user_id, created["id"], "合同写 4800", "4800")

        with _open(client.app) as session:
            item = session.get(InformationItem, uuid.UUID(created["id"]))
            assert item is not None and item.updated_at > before
            [state] = comparison_input_state(session, _actor(user_id), [property_id])
            assert state.item_count == 1
            assert state.max_updated_at == item.updated_at


def test_comparison_input_state_tracks_confirm_exclude_and_restore(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        created = _create(client, property_id, value_text="4500")
        confirmed = _confirm(client, created["id"], created["version"])
        with _open(client.app) as session:
            [state] = comparison_input_state(session, _actor(user_id), [property_id])
            assert state.item_count == 1
            assert state.max_updated_at is not None

        excluded = _post(
            client,
            f"/api/v1/items/{created['id']}/exclude",
            {"version": confirmed["version"]},
        )
        with _open(client.app) as session:
            [state] = comparison_input_state(session, _actor(user_id), [property_id])
            assert state.item_count == 0
            assert state.max_updated_at is None

        _post(
            client,
            f"/api/v1/items/{created['id']}/restore",
            {"version": excluded["version"]},
        )
        with _open(client.app) as session:
            [state] = comparison_input_state(session, _actor(user_id), [property_id])
            assert state.item_count == 1
            assert state.max_updated_at is not None


def test_material_source_deletion_bumps_confirmed_item_updated_at(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, plan_id, property_id = _seed(client)
        created = _create(client, property_id, value_text="4500")
        _confirm(client, created["id"], created["version"])
        with _open(client.app) as session:
            material = _stored_material(session, plan_id, user_id, "source.txt")
            add_material_assertion(
                session,
                _actor(user_id),
                uuid.UUID(created["id"]),
                material.id,
                "4500",
                content_text="4500",
            )
            session.commit()
            material_id = material.id
            before = session.get(InformationItem, uuid.UUID(created["id"])).updated_at

        with _open(client.app) as session:
            delete_material(session, _actor(user_id), material_id)
            session.commit()

        with _open(client.app) as session:
            item = session.get(InformationItem, uuid.UUID(created["id"]))
            assert item is not None and item.updated_at > before


def test_material_assertion_bumps_only_when_source_status_changes(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, plan_id, property_id = _seed(client)
        with _open(client.app) as session:
            item = _stored_item(session, property_id, value_text="4500")
            first = _stored_material(session, plan_id, user_id, "first.txt")
            second = _stored_material(session, plan_id, user_id, "second.txt")
            session.commit()
            item_id = item.id
            before = item.updated_at
            add_material_assertion(
                session, _actor(user_id), item_id, first.id, "4500", content_text="4500"
            )
            session.commit()
            after_first = session.get(InformationItem, item_id).updated_at
            assert after_first > before

            add_material_assertion(
                session, _actor(user_id), item_id, second.id, "4500", content_text="4500"
            )
            session.commit()
            after_second = session.get(InformationItem, item_id).updated_at
            assert after_second == after_first


def test_second_statement_merges_and_duplicate_source_is_ignored(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        created = _create(client, property_id, value_text="4500")
        _confirm(client, created["id"], created["version"])
        first = _register(client, user_id, created["id"], "第一次", "4800")
        second = _register(client, user_id, created["id"], "第二次", "5000")
        duplicate = _register(client, user_id, created["id"], "第一次", "4800")
        assert second.created is False
        assert second.difference_id == first.difference_id
        assert duplicate.assertion_id == first.assertion_id
        assert duplicate.created is False
        roles = _roles(client, uuid.UUID(created["id"]))
        assert roles[first.assertion_id] == "challenger"
        assert roles[second.assertion_id] == "additional"
        with _open(client.app) as session:
            records = session.query(DifferenceRecord).filter_by(item_id=created["id"], status="open").all()
            assert len(records) == 1
            links = session.query(DifferenceRecordAssertion).filter_by(difference_id=first.difference_id).all()
            assert len(links) == 3
        opened = [row for row in _history(client, created["id"]) if row["event_type"] == "difference_opened"]
        assert len(opened) == 1


def test_keep_adopt_split_and_uncertain_have_separate_effects(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        kept = _confirmed(client, property_id, "保持", "4500", "元/月")
        _register(client, user_id, kept["id"], "别的说法", "4800", "元/季")
        kept_body = _resolve(client, kept, "keep", note="维持")
        assert kept_body["difference"]["status"] == "resolved"
        assert kept_body["difference"]["resolution_type"] == "keep_baseline"
        assert kept_body["item"]["value_text"] == "4500"
        assert kept_body["item"]["baseline_value_text"] == "4500"
        assert kept_body["item"]["value_unit"] == "元/月"
        assert kept_body["sibling_items"] is None

        adopted = _confirmed(client, property_id, "采纳", "4500", "元/月")
        challenge = _register(client, user_id, adopted["id"], "新租金", "4800", "元/季")
        adopted_body = _resolve(client, adopted, "adopt")
        assert adopted_body["difference"]["resolution_type"] == "adopt_new"
        assert adopted_body["item"]["value_text"] == "4800"
        assert adopted_body["item"]["baseline_value_text"] == "4800"
        assert adopted_body["item"]["value_unit"] == "元/季"
        detail = client.get(f"/api/v1/items/{adopted['id']}").json()
        baseline = next(row for row in detail["assertions"] if row["is_baseline"])
        assert baseline["id"] == str(challenge.assertion_id)

        uncertain = _confirmed(client, property_id, "存疑", "4500")
        _register(client, user_id, uncertain["id"], "存疑来源", "4800")
        uncertain_body = _resolve(client, uncertain, "uncertain")
        assert uncertain_body["difference"]["status"] == "open"
        assert uncertain_body["difference"]["resolution_type"] is None
        assert uncertain_body["item"]["confirm_status"] == "confirmed"
        assert uncertain_body["item"]["value_text"] == "4500"
        assert uncertain_body["item"]["version"] == uncertain["version"]
        assert "difference_resolved" not in [row["event_type"] for row in _history(client, uncertain["id"])]
        again = _resolve(client, uncertain, "uncertain")
        assert again["item"]["version"] == uncertain["version"]
        kept_after = _resolve(client, uncertain, "keep")
        assert kept_after["difference"]["status"] == "resolved"

        split = _confirmed(client, property_id, "拆分", "4500", condition_label="现租")
        _register(client, user_id, split["id"], "转租说法", "4800")
        split_body = _resolve(client, split, "split", conditions=["转租"])
        assert split_body["difference"]["resolution_type"] == "split_conditions"
        assert len(split_body["sibling_items"]) == 1
        sibling = split_body["sibling_items"][0]
        assert sibling["condition_label"] == "转租"
        assert sibling["confirm_status"] == "pending"
        assert sibling["value_text"] == "4500"
        assert sibling["baseline_value_text"] is None
        assert sibling["baseline_value_unit"] is None
        assert sibling["group_id"] == split_body["item"]["group_id"]
        assert sibling["group_id"] != split["group_id"]
        assert [row["event_type"] for row in _history(client, sibling["id"])] == ["condition_split"]
        assert "recheck" not in [row["event_type"] for row in _history(client, split["id"])]


def test_resolved_difference_stays_resolved_when_a_new_conflict_opens(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        item = _confirmed(client, property_id, "再次", "4500")
        _register(client, user_id, item["id"], "第一冲突", "4800")
        first = _resolve(client, item, "keep")
        item["version"] = first["item"]["version"]
        second = _register(client, user_id, item["id"], "第二冲突", "5000")
        assert second.created is True
        assert second.difference_id != uuid.UUID(first["difference"]["id"])
        listed = client.get(f"/api/v1/items/{item['id']}/differences").json()["items"]
        assert [row["status"] for row in listed] == ["resolved", "open"]
        assert listed[0]["id"] == first["difference"]["id"]


def test_pending_and_excluded_do_not_open_a_difference(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        pending = _create(client, property_id, value_text="4500")
        with pytest.raises(AppError) as pending_error:
            _register(client, user_id, pending["id"], "候选", "4800")
        assert pending_error.value.code == "STATE_ILLEGAL"
        confirmed = _confirm(client, pending["id"], pending["version"])
        excluded = _post(client, f"/api/v1/items/{pending['id']}/exclude", {"version": confirmed["version"]})
        with pytest.raises(AppError) as excluded_error:
            _register(client, user_id, pending["id"], "排除后", "5000")
        assert excluded_error.value.code == "STATE_ILLEGAL"
        assert excluded["confirm_status"] == "excluded"
        with _open(client.app) as session:
            assert session.query(DifferenceRecord).filter_by(item_id=pending["id"]).count() == 0


def test_exclusion_hides_open_difference_without_changing_its_row(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        item = _confirmed(client, property_id, "休眠", "4500")
        opened = _register(client, user_id, item["id"], "冲突", "4800")
        excluded = _post(client, f"/api/v1/items/{item['id']}/exclude", {"version": item["version"]})
        hidden = client.get(f"/api/v1/items/{item['id']}/differences").json()["items"]
        assert hidden == []
        with _open(client.app) as session:
            row = session.get(DifferenceRecord, opened.difference_id)
            assert row is not None
            assert row.status == "open"
            assert row.resolution_type is None
        restored = _post(client, f"/api/v1/items/{item['id']}/restore", {"version": excluded["version"]})
        assert restored["has_open_difference"] is True
        shown = client.get(f"/api/v1/items/{item['id']}/differences").json()["items"]
        assert [row["status"] for row in shown] == ["open"]


def test_history_rows_are_appended_not_rewritten(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        item = _confirmed(client, property_id, "历史", "4500")
        _register(client, user_id, item["id"], "冲突", "4800")
        first = next(row for row in _history(client, item["id"]) if row["event_type"] == "difference_opened")
        _resolve(client, item, "keep")
        again = next(row for row in _history(client, item["id"]) if row["event_type"] == "difference_opened")
        assert again == first
        with _open(client.app) as session:
            stored = session.get(InformationHistory, first["id"])
            assert stored is not None
            assert stored.event_type == "difference_opened"
            assert stored.before_value["value_text"] == "4500"
            assert stored.after_value["value_text"] == "4500"


def test_resolve_api_auth_version_and_repeat(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        item = _confirmed(client, property_id, "接口", "4500")
        opened = _register(client, user_id, item["id"], "冲突", "4800")
        missing = client.post(
            f"/api/v1/differences/{opened.difference_id}/resolve",
            json={"outcome": "keep", "version": item["version"]},
        )
        assert missing.status_code == 403
        assert missing.json()["code"] == "CSRF_INVALID"
        other = _seed(client)
        denied = client.post(
            f"/api/v1/differences/{opened.difference_id}/resolve",
            json={"outcome": "keep", "version": item["version"]},
            headers=_csrf(client),
        )
        assert denied.status_code == 404
        assert denied.json()["code"] == "OVERREACH"
        client.post("/api/v1/auth/logout", headers=_csrf(client))
        _login(client, user_id)
        stale = client.post(
            f"/api/v1/differences/{opened.difference_id}/resolve",
            json={"outcome": "keep", "version": item["version"] - 1},
            headers=_csrf(client),
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == "VERSION_CONFLICT"
        empty = client.post(
            f"/api/v1/differences/{opened.difference_id}/resolve",
            json={"outcome": "split", "version": item["version"], "conditions": []},
            headers=_csrf(client),
        )
        assert empty.status_code == 422
        assert empty.json()["code"] == "VALIDATION_FAILED"
        extra = client.post(
            f"/api/v1/differences/{opened.difference_id}/resolve",
            json={"outcome": "split", "version": item["version"], "original": {}, "sibling": {}},
            headers=_csrf(client),
        )
        assert extra.status_code == 422
        kept = _resolve(client, item, "keep")
        repeat = _resolve(client, {"id": item["id"], "version": kept["item"]["version"]}, "keep")
        assert repeat["item"]["version"] == kept["item"]["version"]
        assert [row["event_type"] for row in _history(client, item["id"])].count("difference_resolved") == 1
        switched = client.post(
            f"/api/v1/differences/{opened.difference_id}/resolve",
            json={"outcome": "adopt", "version": kept["item"]["version"]},
            headers=_csrf(client),
        )
        assert switched.status_code == 409
        assert switched.json()["code"] == "STATE_ILLEGAL"
        listed = client.get(f"/api/v1/items/{item['id']}/differences").json()["items"]
        assert listed[0]["status"] == "resolved"


def test_split_response_lists_the_sibling(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        item = _confirmed(client, property_id, "兄弟", "4500", condition_label="现租")
        _register(client, user_id, item["id"], "另一条件", "4800")
        body = _resolve(client, item, "split", conditions=["转租", "短租"])
        assert [row["condition_label"] for row in body["sibling_items"]] == ["转租", "短租"]
        repeat = _resolve(client, {"id": item["id"], "version": body["item"]["version"]}, "split")
        assert [row["id"] for row in repeat["sibling_items"]] == [row["id"] for row in body["sibling_items"]]
        with _open(client.app) as session:
            assert session.query(InformationItem).filter_by(group_id=body["item"]["group_id"]).count() == 3
            marker = _split_marker(session, uuid.UUID(item["id"]))
            assert marker.reason == "siblings:" + ",".join(row["id"] for row in body["sibling_items"])
            assert session.query(InformationHistory).filter_by(
                item_id=uuid.UUID(item["id"]), event_type="condition_split"
            ).count() == 1


def test_database_rejects_a_second_open_row_bad_status_and_cross_item_link(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        first = _confirmed(client, property_id, "约束一", "4500")
        second = _confirmed(client, property_id, "约束二", "3000")
        opened = _register(client, user_id, first["id"], "冲突", "4800")
        with _open(client.app) as session:
            _expect_constraint(
                session,
                DifferenceRecord(item_id=first["id"], status="open"),
            )
            _expect_constraint(
                session,
                DifferenceRecord(item_id=first["id"], status="resolved"),
            )
            _expect_constraint(
                session,
                DifferenceRecord(
                    item_id=first["id"],
                    status="open",
                    resolution_type="keep_baseline",
                    resolved_at=datetime.now(timezone.utc),
                ),
            )
            other = session.query(InformationItem).filter_by(id=second["id"]).one()
            _expect_constraint(
                session,
                DifferenceRecordAssertion(
                    difference_id=opened.difference_id,
                    item_id=first["id"],
                    assertion_id=other.baseline_assertion_id,
                    role="challenger",
                ),
            )
            existing = (
                session.query(DifferenceRecordAssertion)
                .filter_by(difference_id=opened.difference_id, role="challenger")
                .one()
            )
            _expect_constraint(
                session,
                DifferenceRecordAssertion(
                    difference_id=existing.difference_id,
                    item_id=existing.item_id,
                    assertion_id=existing.assertion_id,
                    role="additional",
                ),
            )


def test_unique_conflict_reloads_the_open_difference(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        item = _confirmed(client, property_id, "并发准备", "4500")
        opened = _register(client, user_id, item["id"], "已有", "4800")
        calls = {"count": 0}
        real = lock_open_difference

        def hide_once(db: Session, item_id: uuid.UUID):
            calls["count"] += 1
            if calls["count"] == 1:
                return None
            return real(db, item_id)

        monkeypatch.setattr("app.modules.archive.difference_service.lock_open_difference", hide_once)
        with _open(client.app) as session:
            stored = session.get(InformationItem, item["id"])
            assert stored is not None
            record, created = _open_difference(session, stored, datetime.now(timezone.utc))
            assert created is False
            assert record.id == opened.difference_id
            session.rollback()


def test_concurrent_registration_keeps_one_open_difference(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        item = _confirmed(client, property_id, "并发", "4500")
        barrier = Barrier(2)
        errors: list[BaseException] = []

        def work(excerpt: str, content: str) -> None:
            session = client.app.state.session_factory()
            try:
                barrier.wait(5)
                register_conflict(
                    session,
                    _actor(user_id),
                    uuid.UUID(item["id"]),
                    ChallengeStatement(excerpt=excerpt, content_text=content),
                )
                session.commit()
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)
                session.rollback()
            finally:
                session.close()

        threads = [
            Thread(target=work, args=("来源甲", "4800")),
            Thread(target=work, args=("来源乙", "5000")),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        assert errors == []
        with _open(client.app) as session:
            rows = session.query(DifferenceRecord).filter_by(item_id=item["id"]).all()
            assert len(rows) == 1
            assert rows[0].status == "open"
            links = session.query(DifferenceRecordAssertion).filter_by(difference_id=rows[0].id).all()
            assert {link.role for link in links} == {"baseline", "challenger", "additional"}
        body = client.get(f"/api/v1/items/{item['id']}").json()
        assert body["value_text"] == "4500"
        assert body["baseline_value_text"] == "4500"


def test_split_without_a_condition_writes_the_first_label_and_leaves_siblings_pending(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        item = _confirmed(client, property_id, "无条件", "4500", "元/月")
        assert item["condition_label"] is None
        _register(client, user_id, item["id"], "另一说法", "4800")
        rejected = client.post(
            f"/api/v1/differences/{_open_id(client, item['id'])}/resolve",
            json={"outcome": "split", "version": item["version"], "conditions": ["只有一项"]},
            headers=_csrf(client),
        )
        assert rejected.status_code == 422
        body = _resolve(client, item, "split", conditions=["现租", "转租"])
        assert body["item"]["condition_label"] == "现租"
        assert body["item"]["confirm_status"] == "confirmed"
        assert body["item"]["value_text"] == "4500"
        assert body["item"]["baseline_value_text"] == "4500"
        assert body["item"]["value_unit"] == "元/月"
        assert len(body["sibling_items"]) == 1
        sibling = body["sibling_items"][0]
        assert sibling["condition_label"] == "转租"
        assert sibling["confirm_status"] == "pending"
        assert sibling["value_text"] == "4500"
        assert sibling["baseline_value_text"] is None
        assert sibling["baseline_value_number"] is None
        assert sibling["baseline_value_bool"] is None
        assert sibling["baseline_value_unit"] is None
        assert sibling["group_id"] == body["item"]["group_id"]
        detail = client.get(f"/api/v1/items/{sibling['id']}").json()
        assert detail["assertions"] == []
        repeat = _resolve(client, {"id": item["id"], "version": body["item"]["version"]}, "split")
        assert [row["id"] for row in repeat["sibling_items"]] == [sibling["id"]]
        with _open(client.app) as session:
            marker = _split_marker(session, uuid.UUID(item["id"]))
            assert marker.reason == "siblings:" + sibling["id"]
            assert session.query(InformationHistory).filter_by(
                item_id=uuid.UUID(item["id"]), event_type="condition_split"
            ).count() == 1
            stored = session.get(InformationItem, sibling["id"])
            assert stored is not None
            assert stored.confirm_status == "pending"
            assert stored.baseline_assertion_id is None
            assert stored.baseline_value_text is None


def test_adopt_keeps_the_earliest_challenger_ahead_of_additional(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        item = _confirmed(client, property_id, "多候选", "4500", "元/月")
        challenger = _register(client, user_id, item["id"], "挑战陈述", "4800", "元/季")
        additional = _register(client, user_id, item["id"], "补充陈述", "5000", "元/年")
        body = _resolve(client, item, "adopt")
        assert body["item"]["value_text"] == "4800"
        assert body["item"]["baseline_value_text"] == "4800"
        assert body["item"]["value_unit"] == "元/季"
        detail = client.get(f"/api/v1/items/{item['id']}").json()
        baseline = next(row for row in detail["assertions"] if row["is_baseline"])
        assert baseline["id"] == str(challenger.assertion_id)
        assert baseline["id"] != str(additional.assertion_id)


def test_adopt_uses_the_earliest_additional_when_no_challenger_exists(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        item = _confirmed(client, property_id, "仅补充", "4500")
        now = datetime.now(timezone.utc)
        item_id = uuid.UUID(item["id"])
        with _open(client.app) as session:
            first = SourceAssertion(
                item_id=item_id,
                source_type="manual",
                excerpt="最早补充",
                content_text="4800",
                source_status="available",
                asserted_at=now,
                asserted_by=user_id,
                created_at=now,
            )
            second = SourceAssertion(
                item_id=item_id,
                source_type="manual",
                excerpt="较晚补充",
                content_text="5000",
                source_status="available",
                asserted_at=now,
                asserted_by=user_id,
                created_at=now,
            )
            session.add_all([first, second])
            session.flush()
            record = DifferenceRecord(item_id=item_id, status="open", opened_at=now, created_at=now)
            session.add(record)
            session.flush()
            session.add_all(
                [
                    DifferenceRecordAssertion(
                        difference_id=record.id,
                        item_id=item_id,
                        assertion_id=first.id,
                        role="additional",
                        added_at=now,
                    ),
                    DifferenceRecordAssertion(
                        difference_id=record.id,
                        item_id=item_id,
                        assertion_id=second.id,
                        role="additional",
                        added_at=now + timedelta(seconds=1),
                    ),
                ]
            )
            session.commit()
            earliest = first.id
        body = _resolve(client, item, "adopt")
        assert body["item"]["value_text"] == "4800"
        assert body["item"]["baseline_value_text"] == "4800"
        detail = client.get(f"/api/v1/items/{item['id']}").json()
        baseline = next(row for row in detail["assertions"] if row["is_baseline"])
        assert baseline["id"] == str(earliest)
        assert baseline["excerpt"] == "最早补充"


def test_same_content_from_different_materials_is_not_merged(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, plan_id, property_id = _seed(client)
        item = _confirmed(client, property_id, "材料", "4500")
        with _open(client.app) as session:
            first = _material(plan_id, user_id, "a.txt")
            second = _material(plan_id, user_id, "b.txt")
            session.add_all([first, second])
            session.commit()
            first_id, second_id = first.id, second.id
        opened = _register_material(client, user_id, item["id"], first_id)
        other = _register_material(client, user_id, item["id"], second_id)
        repeated = _register_material(client, user_id, item["id"], first_id)
        assert opened.assertion_id != other.assertion_id
        assert repeated.assertion_id == opened.assertion_id
        with _open(client.app) as session:
            rows = session.query(SourceAssertion).filter_by(item_id=item["id"], source_type="material").all()
            assert {row.material_id for row in rows} == {first_id, second_id}
            assert len(rows) == 2
            links = session.query(DifferenceRecordAssertion).filter_by(assertion_id=opened.assertion_id).all()
            assert len(links) == 1


def test_number_and_boolean_columns_compare_without_classifying_text() -> None:
    assert column_values_conflict(Decimal("1"), None, Decimal("1.0000"), None) is False
    assert column_values_conflict(Decimal("1"), None, Decimal("2"), None) is True
    assert column_values_conflict(None, True, None, False) is True
    assert column_values_conflict(None, True, None, True) is False
    assert column_values_conflict(None, None, None, None) is None
    assert column_values_conflict(Decimal("1"), None, None, None) is None


def _confirmed(
    client,
    property_id: uuid.UUID,
    name: str,
    value: str,
    unit: str | None = None,
    condition_label: str | None = None,
) -> dict:
    created = _create(
        client,
        property_id,
        name=name,
        value_text=value,
        value_unit=unit,
        condition_label=condition_label,
    )
    confirmed = _confirm(client, created["id"], created["version"])
    confirmed["id"] = created["id"]
    return confirmed


def _material(plan_id: uuid.UUID, user_id: uuid.UUID, title: str) -> Material:
    return Material(
        plan_id=plan_id,
        title=title,
        material_type="text",
        origin="upload",
        content_text="同一段原文",
        mime_type="text/plain",
        byte_size=4,
        parse_status="parsed",
        uploaded_by=user_id,
    )


def _register_material(client, user_id: uuid.UUID, item_id: str, material_id: uuid.UUID):
    with _open(client.app) as session:
        result = register_conflict(
            session,
            _actor(user_id),
            uuid.UUID(item_id),
            ChallengeStatement(
                excerpt="同一段原文",
                source_type="material",
                material_id=material_id,
                content_text="4800",
            ),
        )
        session.commit()
        return result


def _split_marker(session: Session, item_id: uuid.UUID) -> InformationHistory:
    rows = (
        session.query(InformationHistory)
        .filter_by(item_id=item_id, event_type="condition_split")
        .order_by(InformationHistory.id)
        .all()
    )
    return rows[-1]


def _register(client, user_id: uuid.UUID, item_id: str, excerpt: str, content: str, unit: str | None = None):
    with _open(client.app) as session:
        result = register_conflict(
            session,
            _actor(user_id),
            uuid.UUID(item_id),
            ChallengeStatement(excerpt=excerpt, content_text=content, unit=unit),
        )
        session.commit()
        return result


def _resolve(client, item: dict, outcome: str, **extra: object) -> dict:
    payload: dict[str, object] = {"outcome": outcome, "version": item["version"]}
    payload.update(extra)
    response = client.post(
        f"/api/v1/differences/{_open_id(client, item['id'])}/resolve",
        json=payload,
        headers=_csrf(client),
    )
    assert response.status_code == 200, response.text
    return response.json()


def _open_id(client, item_id: str) -> str:
    rows = client.get(f"/api/v1/items/{item_id}/differences").json()["items"]
    opened = [row for row in rows if row["status"] == "open"]
    if opened:
        return opened[-1]["id"]
    return rows[-1]["id"]


def _roles(client, item_id: uuid.UUID) -> dict[uuid.UUID, str]:
    with _open(client.app) as session:
        links = session.query(DifferenceRecordAssertion).filter_by(item_id=item_id).all()
        return {link.assertion_id: link.role for link in links}


def _expect_constraint(session: Session, row: object) -> None:
    with pytest.raises(IntegrityError):
        with session.begin_nested():
            session.add(row)
            session.flush()
