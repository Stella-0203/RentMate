"""Recheck entry and ITEM-07 disposition."""

import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.settings import Settings
from app.main import create_app
from app.modules.archive.difference_service import ChallengeStatement, register_conflict
from app.modules.archive.item_models import DifferenceRecord, DifferenceRecordAssertion, InformationItem, SourceAssertion
from app.modules.archive.items_service import add_material_assertion, retire_material_sources
from app.modules.archive.models import Material
from app.modules.archive.recheck_service import SourceRevision, apply_source_revision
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
    _register,
    _seed,
)


def test_substantive_revision_enters_recheck_without_opening_a_difference(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        created = _create(client, property_id, value_text="4500", value_unit="元/月")
        confirmed = _confirm(client, created["id"], created["version"])
        entered = _revise(client, user_id, created["id"], _assertion_id(client, created["id"]), "新说法")
        assert entered.confirm_status == "recheck"
        assert entered.value_text == "4500"
        assert entered.baseline_value_text == "4500"
        assert entered.value_unit == "元/月"
        assert entered.version == confirmed["version"] + 1
        assert client.get(f"/api/v1/items/{created['id']}/differences").json()["items"] == []
        history = _history(client, created["id"])
        assert history[-1]["event_type"] == "recheck_entered"
        assert history[-1]["before_value"]["value_text"] == "4500"
        assert history[-1]["after_value"]["value_text"] == "新说法"
        again = _revise(client, user_id, created["id"], _assertion_id(client, created["id"], baseline=False), "又一次")
        assert again.confirm_status == "recheck"
        assert again.value_text == "4500"
        assert again.baseline_value_text == "4500"
        assert client.get(f"/api/v1/items/{created['id']}/differences").json()["items"] == []


def test_non_substantive_revision_records_source_revised(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        created = _create(client, property_id, value_text="4500")
        confirmed = _confirm(client, created["id"], created["version"])
        revised = _revise(
            client,
            user_id,
            created["id"],
            _assertion_id(client, created["id"]),
            "4500",
            excerpt="租金仍是 4500",
        )
        assert revised.confirm_status == "confirmed"
        assert revised.value_text == "4500"
        assert revised.baseline_value_text == "4500"
        assert revised.version == confirmed["version"]
        assert client.get(f"/api/v1/items/{created['id']}").json()["recheck_context"] is None
        events = [row["event_type"] for row in _history(client, created["id"])]
        assert events[-1] == "source_revised"
        assert "recheck_entered" not in events


def test_pending_and_excluded_revisions_do_not_enter_recheck(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        pending = _create(client, property_id, value_text="4500")
        refreshed = _revise(client, user_id, pending["id"], _assertion_id(client, pending["id"]), "4800")
        assert refreshed.confirm_status == "pending"
        assert refreshed.value_text == "4800"
        assert refreshed.baseline_value_text is None
        assert [row["event_type"] for row in _history(client, pending["id"])][-1] == "source_revised"
        created = _create(client, property_id, name="押金", value_text="押一付三")
        confirmed = _confirm(client, created["id"], created["version"])
        excluded = _post(client, f"/api/v1/items/{created['id']}/exclude", {"version": confirmed["version"]})
        kept = _revise(client, user_id, created["id"], _assertion_id(client, created["id"]), "押二付一")
        assert kept.confirm_status == "excluded"
        assert kept.value_text == "押一付三"
        assert kept.baseline_value_text == "押一付三"
        assert kept.version == excluded["version"]
        events = [row["event_type"] for row in _history(client, created["id"])]
        assert events[-1] == "source_revised"
        assert "recheck_entered" not in events


def test_material_delete_does_not_enter_recheck(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, plan_id, property_id = _seed(client)
        created = _create(client, property_id, value_text="4500")
        confirmed = _confirm(client, created["id"], created["version"])
        with _open(client.app) as session:
            material = Material(
                plan_id=plan_id,
                title="note.txt",
                material_type="text",
                origin="upload",
                content_text="租金 4500",
                mime_type="text/plain",
                byte_size=len("租金 4500".encode()),
                parse_status="parsed",
                uploaded_by=user_id,
            )
            session.add(material)
            session.commit()
            material_id = material.id
        with _open(client.app) as session:
            add_material_assertion(
                session,
                _actor(user_id),
                uuid.UUID(created["id"]),
                material_id,
                "租金 4500",
                content_text="4500",
            )
            session.commit()
        with _open(client.app) as session:
            retire_material_sources(session, material_id, user_id)
            session.commit()
        detail = client.get(f"/api/v1/items/{created['id']}").json()
        assert detail["confirm_status"] == "confirmed"
        assert detail["value_text"] == "4500"
        assert detail["baseline_value_text"] == "4500"
        assert detail["version"] == confirmed["version"]
        events = [row["event_type"] for row in _history(client, created["id"])]
        assert "source_deleted" in events
        assert "recheck_entered" not in events


def test_disappeared_assertion_enters_recheck_without_rewriting_the_source(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        created = _create(client, property_id, value_text="4500")
        _confirm(client, created["id"], created["version"])
        assertion_id = _assertion_id(client, created["id"])
        entered = _revise(client, user_id, created["id"], assertion_id, None, disappeared=True)
        assert entered.confirm_status == "recheck"
        assert entered.value_text == "4500"
        assert entered.baseline_value_text == "4500"
        context = client.get(f"/api/v1/items/{created['id']}").json()["recheck_context"]
        assert context["before"]["value_text"] == "4500"
        assert context["after"]["value_text"] is None
        with _open(client.app) as session:
            rows = session.query(SourceAssertion).filter_by(item_id=created["id"]).all()
            assert len(rows) == 1
            assert rows[0].content_text == "4500"
            assert rows[0].source_status == "available"
            assert rows[0].superseded_by is None
        assert client.get(f"/api/v1/items/{created['id']}/differences").json()["items"] == []


def test_repeated_disappearance_keeps_the_current_recheck(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        created = _create(client, property_id, value_text="4500")
        _confirm(client, created["id"], created["version"])
        assertion_id = _assertion_id(client, created["id"])
        entered = _revise(client, user_id, created["id"], assertion_id, None, disappeared=True)
        assert entered.confirm_status == "recheck"
        repeated = _revise(client, user_id, created["id"], assertion_id, None, disappeared=True)
        assert repeated.version == entered.version
        assert repeated.value_text == "4500"
        assert repeated.baseline_value_text == "4500"
        assert [row["event_type"] for row in _history(client, created["id"])].count("recheck_entered") == 1
        with _open(client.app) as session:
            source = session.get(SourceAssertion, assertion_id)
            assert source is not None
            assert source.content_text == "4500"
            assert source.source_status == "available"
        revised = _revise(client, user_id, created["id"], assertion_id, "新修订")
        assert revised.confirm_status == "recheck"
        assert revised.version == entered.version + 1
        assert revised.value_text == "4500"
        assert revised.baseline_value_text == "4500"
        history = _history(client, created["id"])
        assert [row["event_type"] for row in history].count("recheck_entered") == 2
        assert history[-1]["after_value"]["value_text"] == "新修订"


def test_recheck_context_keeps_before_and_after_apart(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        created = _create(client, property_id, value_text="非人为损坏由房东承担")
        confirmed = _confirm(client, created["id"], created["version"])
        _revise(client, user_id, created["id"], _assertion_id(client, created["id"]), "所有损坏均由租客承担")
        first = client.get(f"/api/v1/items/{created['id']}").json()
        context = first["recheck_context"]
        assert context["baseline"]["value_text"] == "非人为损坏由房东承担"
        assert context["before"]["value_text"] == "非人为损坏由房东承担"
        assert context["after"]["value_text"] == "所有损坏均由租客承担"
        assert context["before"]["excerpt"] != context["after"]["excerpt"]
        assert context["source"]["source_type"] == "manual"
        assert first["version"] == confirmed["version"] + 1
        with _open(client.app) as session:
            session.execute(
                text("UPDATE source_assertions SET excerpt = NULL WHERE item_id = :id"),
                {"id": created["id"]},
            )
            session.commit()
        second = client.get(f"/api/v1/items/{created['id']}").json()
        assert second["confirm_status"] == "recheck"
        assert second["version"] == first["version"]
        assert second["recheck_context"]["before"]["value_text"] == "非人为损坏由房东承担"
        assert second["recheck_context"]["before"]["excerpt"] == "非人为损坏由房东承担"
        assert second["recheck_context"]["after"]["value_text"] == "所有损坏均由租客承担"
        third = client.get(f"/api/v1/items/{created['id']}").json()
        assert third["confirm_status"] == "recheck"
        assert third["version"] == second["version"]


def test_keep_restores_confirmation_and_repeat_is_idempotent(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        created = _confirmed_revision(client, user_id, property_id, "4500", "4800")
        kept = _dispose(client, created, "keep")
        assert len(kept["items"]) == 1
        item = kept["items"][0]
        assert item["confirm_status"] == "confirmed"
        assert item["value_text"] == "4500"
        assert item["baseline_value_text"] == "4500"
        assert item["version"] == created["version"] + 1
        assert client.get(f"/api/v1/items/{created['id']}").json()["recheck_context"] is None
        assert [row["event_type"] for row in _history(client, created["id"])].count("recheck_resolved") == 1
        repeated = _dispose(client, item, "keep")
        assert repeated["items"][0]["version"] == item["version"]
        assert [row["event_type"] for row in _history(client, created["id"])].count("recheck_resolved") == 1
        stale = client.post(
            f"/api/v1/items/{created['id']}/recheck",
            json={"outcome": "keep", "version": created["version"]},
            headers=_csrf(client),
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == "VERSION_CONFLICT"
        switched = client.post(
            f"/api/v1/items/{created['id']}/recheck",
            json={"outcome": "adopt", "version": item["version"]},
            headers=_csrf(client),
        )
        assert switched.status_code == 409
        assert switched.json()["code"] == "STATE_ILLEGAL"


def test_adopt_uses_submitted_value_or_the_revision_assertion(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        submitted = _confirmed_revision(client, user_id, property_id, "4500", "来源新值", unit="元/月")
        old_baseline = _assertion_id(client, submitted["id"])
        revision_id = _revision_id(client, submitted["id"])
        adopted = _dispose(
            client,
            submitted,
            "adopt",
            {"value_text": "用户值", "value_unit": "元/月"},
        )
        item = adopted["items"][0]
        assert item["confirm_status"] == "confirmed"
        assert item["value_text"] == "用户值"
        assert item["baseline_value_text"] == "用户值"
        assert item["value_unit"] == "元/月"
        assert item["baseline_value_unit"] == "元/月"
        with _open(client.app) as session:
            previous = session.get(SourceAssertion, old_baseline)
            revised = session.get(SourceAssertion, revision_id)
            accepted = session.get(SourceAssertion, uuid.UUID(_baseline_assertion(client, submitted["id"])))
            assert previous is not None and revised is not None and accepted is not None
            assert revised.content_text == "来源新值"
            assert revised.superseded_by is None
            assert accepted.id != revised.id
            assert accepted.content_text == "用户值"
            assert accepted.source_type == "manual"
            assert previous.superseded_by == accepted.id
        repeated = _dispose(client, item, "adopt", {"value_text": "另一值"})
        assert repeated["items"][0]["value_text"] == "用户值"
        assert [row["event_type"] for row in _history(client, submitted["id"])].count("recheck_resolved") == 1

        sourced = _confirmed_revision(client, user_id, property_id, "4500", "4800", unit="元/月", revised_unit="元/季")
        previous_id = _assertion_id(client, sourced["id"])
        source_id = _revision_id(client, sourced["id"])
        taken = _dispose(client, sourced, "adopt")
        taken_item = taken["items"][0]
        assert taken_item["value_text"] == "4800"
        assert taken_item["baseline_value_text"] == "4800"
        assert taken_item["value_unit"] == "元/季"
        assert taken_item["baseline_value_unit"] == "元/季"
        assert _baseline_assertion(client, sourced["id"]) == str(source_id)
        with _open(client.app) as session:
            previous = session.get(SourceAssertion, previous_id)
            revised = session.get(SourceAssertion, source_id)
            assert previous is not None and revised is not None
            assert previous.superseded_by == revised.id
            assert revised.content_text == "4800"
            assert revised.unit == "元/季"


def test_split_confirms_submitted_original_and_sibling(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        created = _confirmed_revision(client, user_id, property_id, "所有损坏由房东承担", "所有损坏由租客承担")
        missing_original = client.post(
            f"/api/v1/items/{created['id']}/recheck",
            json={
                "outcome": "split",
                "version": created["version"],
                "payload": {"sibling": {"value_text": "租客承担", "condition_label": "非人为"}},
            },
            headers=_csrf(client),
        )
        assert missing_original.status_code == 422
        assert missing_original.json()["code"] == "VALIDATION_FAILED"
        missing_sibling = client.post(
            f"/api/v1/items/{created['id']}/recheck",
            json={
                "outcome": "split",
                "version": created["version"],
                "payload": {"original": {"value_text": "房东承担", "condition_label": "人为"}},
            },
            headers=_csrf(client),
        )
        assert missing_sibling.status_code == 422
        assert missing_sibling.json()["code"] == "VALIDATION_FAILED"
        missing_label = client.post(
            f"/api/v1/items/{created['id']}/recheck",
            json={
                "outcome": "split",
                "version": created["version"],
                "payload": {
                    "original": {"value_text": "房东承担"},
                    "sibling": {"value_text": "租客承担", "condition_label": "非人为"},
                },
            },
            headers=_csrf(client),
        )
        assert missing_label.status_code == 422
        split = _dispose(
            client,
            created,
            "split",
            {
                "original": {"value_text": "房东承担", "condition_label": "人为损坏"},
                "sibling": {
                    "name": "维修责任",
                    "value_text": "租客承担",
                    "condition_label": "非人为损坏",
                },
            },
        )
        assert len(split["items"]) == 2
        original, sibling = split["items"]
        assert original["confirm_status"] == "confirmed"
        assert sibling["confirm_status"] == "confirmed"
        assert original["value_text"] == "房东承担"
        assert original["baseline_value_text"] == "房东承担"
        assert original["condition_label"] == "人为损坏"
        assert sibling["value_text"] == "租客承担"
        assert sibling["baseline_value_text"] == "租客承担"
        assert sibling["condition_label"] == "非人为损坏"
        assert sibling["name"] == "维修责任"
        assert sibling["value_text"] != "所有损坏由房东承担"
        assert original["group_id"] is not None
        assert sibling["group_id"] == original["group_id"]
        original_detail = client.get(f"/api/v1/items/{original['id']}").json()
        sibling_detail = client.get(f"/api/v1/items/{sibling['id']}").json()
        assert any(row["is_baseline"] for row in original_detail["assertions"])
        assert any(row["is_baseline"] for row in sibling_detail["assertions"])
        assert _baseline_assertion(client, sibling["id"]) != _baseline_assertion(client, original["id"])
        assert [row["event_type"] for row in _history(client, original["id"])][-2:] == [
            "recheck_resolved",
            "condition_split",
        ]
        assert [row["event_type"] for row in _history(client, sibling["id"])] == ["created", "confirmed"]
        repeated = _dispose(client, original, "split", {"original": {"value_text": "别的", "condition_label": "别的"}})
        assert [row["id"] for row in repeated["items"]] == [original["id"], sibling["id"]]
        with _open(client.app) as session:
            count = session.query(InformationItem).filter_by(group_id=uuid.UUID(original["group_id"])).count()
        assert count == 2
        switched = client.post(
            f"/api/v1/items/{original['id']}/recheck",
            json={"outcome": "keep", "version": original["version"]},
            headers=_csrf(client),
        )
        assert switched.status_code == 409
        assert switched.json()["code"] == "STATE_ILLEGAL"


def test_second_split_returns_only_that_cycle_sibling(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        created = _confirmed_revision(client, user_id, property_id, "所有损坏由房东承担", "所有损坏由租客承担")
        first = _dispose(
            client,
            created,
            "split",
            {
                "original": {"value_text": "房东承担", "condition_label": "人为损坏"},
                "sibling": {"value_text": "租客承担", "condition_label": "非人为损坏"},
            },
        )
        original, first_sibling = first["items"]
        assert [row["id"] for row in first["items"]] == [original["id"], first_sibling["id"]]
        entered = _revise(client, user_id, original["id"], _assertion_id(client, original["id"]), "第二轮来源")
        assert entered.confirm_status == "recheck"
        second = _dispose(
            client,
            {"id": original["id"], "version": entered.version},
            "split",
            {
                "original": {"value_text": "房东承担", "condition_label": "人为损坏"},
                "sibling": {"value_text": "各自承担", "condition_label": "自然损耗"},
            },
        )
        assert len(second["items"]) == 2
        assert second["items"][0]["id"] == original["id"]
        second_sibling = second["items"][1]
        assert second_sibling["id"] != first_sibling["id"]
        assert second_sibling["value_text"] == "各自承担"
        assert second_sibling["confirm_status"] == "confirmed"
        repeated = _dispose(
            client,
            second["items"][0],
            "split",
            {"original": {"value_text": "别的", "condition_label": "别的"}},
        )
        assert [row["id"] for row in repeated["items"]] == [original["id"], second_sibling["id"]]
        kept = client.get(f"/api/v1/items/{first_sibling['id']}").json()
        assert kept["confirm_status"] == first_sibling["confirm_status"]
        assert kept["value_text"] == first_sibling["value_text"]
        assert kept["baseline_value_text"] == first_sibling["baseline_value_text"]
        assert kept["version"] == first_sibling["version"]
        with _open(client.app) as session:
            count = session.query(InformationItem).filter_by(group_id=uuid.UUID(original["group_id"])).count()
        assert count == 3


def test_uncertain_opens_at_most_one_difference(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        fresh = _confirmed_revision(client, user_id, property_id, "4500", "4800")
        opened = _dispose(client, fresh, "uncertain")
        assert len(opened["items"]) == 1
        assert opened["items"][0]["confirm_status"] == "recheck"
        assert opened["items"][0]["value_text"] == "4500"
        assert opened["items"][0]["baseline_value_text"] == "4500"
        assert opened["items"][0]["version"] == fresh["version"]
        assert opened["items"][0]["has_open_difference"] is True
        listed = client.get(f"/api/v1/items/{fresh['id']}/differences").json()["items"]
        assert len(listed) == 1
        assert listed[0]["status"] == "open"
        assert listed[0]["assertions"] == []
        events = [row["event_type"] for row in _history(client, fresh["id"])]
        assert events.count("difference_opened") == 1
        assert "recheck_resolved" not in events
        repeated = _dispose(client, fresh, "uncertain")
        assert repeated["items"][0]["version"] == fresh["version"]
        assert len(client.get(f"/api/v1/items/{fresh['id']}/differences").json()["items"]) == 1
        assert [row["event_type"] for row in _history(client, fresh["id"])].count("difference_opened") == 1

        existing = _create(client, property_id, name="已有差异", value_text="4500")
        confirmed = _confirm(client, existing["id"], existing["version"])
        with _open(client.app) as session:
            register_conflict(
                session,
                _actor(user_id),
                uuid.UUID(existing["id"]),
                ChallengeStatement(excerpt="另一说法", content_text="5000"),
            )
            session.commit()
        before = _difference_assertion_ids(client, existing["id"])
        entered = _revise(client, user_id, existing["id"], _assertion_id(client, existing["id"]), "5200")
        assert entered.confirm_status == "recheck"
        assert len(client.get(f"/api/v1/items/{existing['id']}/differences").json()["items"]) == 1
        marked = _dispose(client, {"id": existing["id"], "version": entered.version}, "uncertain")
        assert marked["items"][0]["confirm_status"] == "recheck"
        assert marked["items"][0]["baseline_value_text"] == "4500"
        assert len(client.get(f"/api/v1/items/{existing['id']}/differences").json()["items"]) == 1
        assert _difference_assertion_ids(client, existing["id"]) == before
        assert [row["event_type"] for row in _history(client, existing["id"])].count("difference_opened") == 1
        assert "recheck_resolved" not in [row["event_type"] for row in _history(client, existing["id"])]
        assert confirmed["confirm_status"] == "confirmed"


def test_recheck_guards_version_state_owner_csrf_and_exclusion(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        pending = _create(client, property_id, value_text="4500")
        pending_call = client.post(
            f"/api/v1/items/{pending['id']}/recheck",
            json={"outcome": "keep", "version": pending["version"]},
            headers=_csrf(client),
        )
        assert pending_call.status_code == 409
        assert pending_call.json()["code"] == "STATE_ILLEGAL"
        created = _confirmed_revision(client, user_id, property_id, "4500", "4800")
        stale = client.post(
            f"/api/v1/items/{created['id']}/recheck",
            json={"outcome": "keep", "version": created["version"] - 1},
            headers=_csrf(client),
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == "VERSION_CONFLICT"
        missing_csrf = client.post(
            f"/api/v1/items/{created['id']}/recheck",
            json={"outcome": "keep", "version": created["version"]},
        )
        assert missing_csrf.status_code == 403
        assert missing_csrf.json()["code"] == "CSRF_INVALID"
        excluded = client.post(
            f"/api/v1/items/{created['id']}/exclude",
            json={"version": created["version"]},
            headers=_csrf(client),
        )
        assert excluded.status_code == 409
        assert excluded.json()["code"] == "STATE_ILLEGAL"
        with pytest.raises(AppError) as rejected:
            with _open(client.app) as session:
                register_conflict(
                    session,
                    _actor(user_id),
                    uuid.UUID(created["id"]),
                    ChallengeStatement(excerpt="冲突", content_text="5000"),
                )
        assert rejected.value.code == "STATE_ILLEGAL"
        other = _register(client)
        denied = client.post(
            f"/api/v1/items/{created['id']}/recheck",
            json={"outcome": "keep", "version": created["version"]},
            headers=_csrf(client),
        )
        assert denied.status_code == 404
        assert denied.json()["code"] == "OVERREACH"
        _login(client, user_id)
        kept = _dispose(client, created, "keep")
        assert kept["items"][0]["confirm_status"] == "confirmed"
        assert other is not None


def test_confirm_from_recheck_is_rejected(tmp_path: Path) -> None:
    """D-104: recheck is closed only by keep/adopt/split/uncertain."""
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        created = _confirmed_revision(client, user_id, property_id, "4500", "4800")
        response = client.post(
            f"/api/v1/items/{created['id']}/confirm",
            json={"version": created["version"], "value": {"value_text": "4700"}},
            headers=_csrf(client),
        )
        assert response.status_code == 409, response.text
        assert response.json()["code"] == "STATE_ILLEGAL"
        detail = client.get(f"/api/v1/items/{created['id']}").json()
        assert detail["confirm_status"] == "recheck"
        assert detail["baseline_value_text"] == "4500"
        assert detail["version"] == created["version"]
        events = [row["event_type"] for row in _history(client, created["id"])]
        assert "recheck_resolved" not in events


def test_openapi_recheck_matches_the_contract(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            _env_file=None,
            database_url="postgresql+psycopg://rentmate:change-me@127.0.0.1:1/rentmate",
            storage_dir=str(tmp_path / "uploads"),
            llm_enabled=False,
        )
    )
    spec = app.openapi()
    operation = spec["paths"]["/api/v1/items/{iid}/recheck"]["post"]
    body = _schema(spec, operation["requestBody"]["content"]["application/json"]["schema"])
    assert set(body["required"]) == {"outcome", "version"}
    payload = _schema(spec, body["properties"]["payload"])
    assert {"original", "sibling", "value_text", "value_number", "value_bool", "value_unit"} <= set(payload["properties"])
    original = _schema(spec, payload["properties"]["original"])
    sibling = _schema(spec, payload["properties"]["sibling"])
    assert "condition_label" in original["properties"]
    assert "condition_label" in sibling["properties"]
    response = _schema(spec, operation["responses"]["200"]["content"]["application/json"]["schema"])
    assert response["required"] == ["items"]
    assert "/api/v1/differences/{did}/resolve" in spec["paths"]


def _confirmed_revision(
    client: TestClient,
    user_id: uuid.UUID,
    property_id: uuid.UUID,
    current: str,
    revised: str,
    *,
    unit: str | None = None,
    revised_unit: str | None = None,
) -> dict:
    overrides: dict[str, object] = {"value_text": current}
    if unit is not None:
        overrides["value_unit"] = unit
    created = _create(client, property_id, **overrides)
    confirmed = _confirm(client, created["id"], created["version"])
    entered = _revise(
        client,
        user_id,
        created["id"],
        _assertion_id(client, created["id"]),
        revised,
        unit=revised_unit if revised_unit is not None else unit,
    )
    return {"id": created["id"], "version": entered.version, "confirmed_version": confirmed["version"]}


def _revise(
    client: TestClient,
    user_id: uuid.UUID,
    item_id: str,
    assertion_id: uuid.UUID,
    content_text: str | None,
    *,
    excerpt: str | None = None,
    unit: str | None = None,
    disappeared: bool = False,
):
    with _open(client.app) as session:
        result = apply_source_revision(
            session,
            _actor(user_id),
            uuid.UUID(item_id),
            SourceRevision(
                assertion_id=assertion_id,
                content_text=content_text,
                unit=unit,
                excerpt=excerpt,
                disappeared=disappeared,
            ),
        )
        session.commit()
        return result


def _dispose(client: TestClient, item: dict, outcome: str, payload: dict | None = None) -> dict:
    body: dict[str, object] = {"outcome": outcome, "version": item["version"]}
    if payload is not None:
        body["payload"] = payload
    return _post(client, f"/api/v1/items/{item['id']}/recheck", body)


def _assertion_id(client: TestClient, item_id: str, *, baseline: bool = True) -> uuid.UUID:
    rows = client.get(f"/api/v1/items/{item_id}").json()["assertions"]
    if baseline:
        chosen = next((row for row in rows if row["is_baseline"]), rows[0])
    else:
        chosen = next(row for row in rows if not row["is_baseline"])
    return uuid.UUID(chosen["id"])


def _baseline_assertion(client: TestClient, item_id: str) -> str:
    rows = client.get(f"/api/v1/items/{item_id}").json()["assertions"]
    return next(row["id"] for row in rows if row["is_baseline"])


def _revision_id(client: TestClient, item_id: str) -> uuid.UUID:
    with _open(client.app) as session:
        row = (
            session.query(SourceAssertion)
            .filter(SourceAssertion.item_id == uuid.UUID(item_id), SourceAssertion.revision_of.is_not(None))
            .one()
        )
        return row.id


def _difference_assertion_ids(client: TestClient, item_id: str) -> set[uuid.UUID]:
    with _open(client.app) as session:
        record = session.query(DifferenceRecord).filter_by(item_id=uuid.UUID(item_id), status="open").one()
        links = session.query(DifferenceRecordAssertion).filter_by(difference_id=record.id).all()
        return {link.assertion_id for link in links}


def _schema(spec: dict, schema: dict) -> dict:
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        return spec["components"]["schemas"][name]
    for option in schema.get("anyOf", []):
        if option.get("type") != "null":
            return _schema(spec, option)
    if "allOf" in schema:
        merged: dict = {"properties": {}, "required": []}
        for option in schema["allOf"]:
            resolved = _schema(spec, option)
            merged["properties"].update(resolved.get("properties", {}))
            merged["required"].extend(resolved.get("required", []))
        return merged
    return schema
