"""M04 material-link targets: viewing_record, viewing_observation, issue."""

import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.modules.archive import service as archive_service
from app.modules.archive.repo import list_active_links
from app.modules.issue.models import Issue
from app.modules.viewing.models import ViewingObservation, ViewingRecord
from app.shared.errors import AppError
from tests.test_materials import (
    _api,
    _csrf,
    _extra_property,
    _open,
    _register,
    _seed_app,
)


def _viewing(app, property_id: uuid.UUID) -> uuid.UUID:
    with _open(app) as session:
        record = ViewingRecord(
            property_id=property_id,
            viewed_at=datetime.now(timezone.utc),
            checklist=[],
        )
        session.add(record)
        session.commit()
        return record.id


def _observation(app, viewing_id: uuid.UUID) -> uuid.UUID:
    with _open(app) as session:
        row = ViewingObservation(
            viewing_record_id=viewing_id,
            content="观察",
            observed_at=datetime.now(timezone.utc),
        )
        session.add(row)
        session.commit()
        return row.id


def _issue(app, property_id: uuid.UUID, user_id: uuid.UUID) -> uuid.UUID:
    with _open(app) as session:
        row = Issue(
            property_id=property_id,
            title="问题",
            description=None,
            status="tracking",
            origin="manual",
            created_by=user_id,
        )
        session.add(row)
        session.commit()
        return row.id


def _targets(app, property_id, user_id):
    viewing = _viewing(app, property_id)
    return {
        "viewing_record": viewing,
        "viewing_observation": _observation(app, viewing),
        "issue": _issue(app, property_id, user_id),
    }


def _link(client: TestClient, material_id, target_type: str, target_id, headers):
    return client.post(
        f"/api/v1/materials/{material_id}/links",
        json={"target_type": target_type, "target_id": str(target_id)},
        headers=headers,
    )


def _unlink(client: TestClient, material_id, target_type: str, target_id, headers):
    return client.delete(
        f"/api/v1/materials/{material_id}/links/{target_type}/{target_id}",
        headers=headers,
    )


def test_three_targets_same_plan_success_duplicate_and_unlink(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        owner = _register(client)
        plan_id, property_id = _seed_app(client.app, owner)
        extra_property = _extra_property(client.app, plan_id)
        headers = _csrf(client, owner)
        material = client.post(
            f"/api/v1/properties/{property_id}/materials",
            json={"content_text": "target material"},
            headers=headers,
        )
        assert material.status_code == 202, material.text
        material_id = material.json()["material"]["id"]
        targets = _targets(client.app, extra_property, owner)

        for target_type, target_id in targets.items():
            created = _link(client, material_id, target_type, target_id, headers)
            assert created.status_code == 201, (target_type, created.text)
            duplicate = _link(client, material_id, target_type, target_id, headers)
            assert duplicate.status_code == 409, (target_type, duplicate.text)
            assert duplicate.json()["code"] == "STATE_ILLEGAL"
            removed = _unlink(client, material_id, target_type, target_id, headers)
            assert removed.status_code == 204, (target_type, removed.text)

        # property/communication remain supported.
        assert _link(client, material_id, "property", extra_property, headers).status_code == 201


def test_three_targets_missing_cross_plan_and_other_user_are_404(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        owner = _register(client)
        other = _register(client)
        _plan, property_id = _seed_app(client.app, owner)
        _other_plan, other_property = _seed_app(client.app, other)
        _cross_plan, cross_property = _seed_app(client.app, owner)
        headers = _csrf(client, owner)
        material = client.post(
            f"/api/v1/properties/{property_id}/materials",
            json={"content_text": "target material"},
            headers=headers,
        )
        assert material.status_code == 202, material.text
        material_id = material.json()["material"]["id"]

        same_targets = _targets(client.app, property_id, owner)
        cross_targets = _targets(client.app, cross_property, owner)
        other_targets = _targets(client.app, other_property, other)

        for target_type, target_id in same_targets.items():
            missing = _link(client, material_id, target_type, uuid.uuid4(), headers)
            assert missing.status_code == 404, (target_type, missing.text)
            assert missing.json()["code"] == "OVERREACH"

            cross = _link(
                client, material_id, target_type, cross_targets[target_type], headers
            )
            assert cross.status_code == 404, (target_type, cross.text)
            assert cross.json()["code"] == "OVERREACH"

            foreign = _link(
                client, material_id, target_type, other_targets[target_type], headers
            )
            assert foreign.status_code == 404, (target_type, foreign.text)
            assert foreign.json()["code"] == "OVERREACH"

        # verification_task remains unsupported (no table).
        unsupported = _link(
            client, material_id, "verification_task", uuid.uuid4(), headers
        )
        assert unsupported.status_code == 404
        assert unsupported.json()["code"] == "OVERREACH"


def _trusted_material(client: TestClient, property_id: uuid.UUID, headers) -> uuid.UUID:
    uploaded = client.post(
        f"/api/v1/properties/{property_id}/materials",
        json={"content_text": "trusted contract"},
        headers=headers,
    )
    assert uploaded.status_code == 202, uploaded.text
    return uuid.UUID(uploaded.json()["material"]["id"])


def _trusted_link(session, *, owner, material_id, property_id, task_id):
    return archive_service.link_verification_material(
        session,
        user_id=owner,
        material_id=material_id,
        property_id=property_id,
        verification_task_id=task_id,
    )


def test_trusted_verification_link_is_idempotent_and_public_api_stays_closed(
    tmp_path: Path,
) -> None:
    with _api(tmp_path) as client:
        owner = _register(client)
        _plan_id, property_id = _seed_app(client.app, owner)
        headers = _csrf(client, owner)
        material_id = _trusted_material(client, property_id, headers)
        task_id = uuid.uuid4()

        with _open(client.app) as session:
            first = _trusted_link(
                session,
                owner=owner,
                material_id=material_id,
                property_id=property_id,
                task_id=task_id,
            )
            session.commit()
            first_id = first.id

        with _open(client.app) as session:
            second = _trusted_link(
                session,
                owner=owner,
                material_id=material_id,
                property_id=property_id,
                task_id=task_id,
            )
            assert second.id == first_id
            active = [
                link
                for link in list_active_links(session, material_id)
                if link.target_type == "verification_task"
            ]
            assert len(active) == 1

        public = _link(client, material_id, "verification_task", task_id, headers)
        assert public.status_code == 404
        assert public.json()["code"] == "OVERREACH"

        # W3-C/E4: public unlink is fail-closed for the same trusted target.
        public_unlink = _unlink(
            client, material_id, "verification_task", task_id, headers
        )
        assert public_unlink.status_code == 404
        assert public_unlink.json()["code"] == "OVERREACH"
        with _open(client.app) as session:
            active = [
                link
                for link in list_active_links(session, material_id)
                if link.target_type == "verification_task"
            ]
            assert len(active) == 1


def test_trusted_verification_link_rejects_cross_plan_and_foreign_owner(
    tmp_path: Path,
) -> None:
    with _api(tmp_path) as client:
        owner = _register(client)
        other = _register(client)
        _plan_id, property_id = _seed_app(client.app, owner)
        _cross_plan, cross_property = _seed_app(client.app, owner)
        _other_plan, other_property = _seed_app(client.app, other)
        headers = _csrf(client, owner)
        material_id = _trusted_material(client, property_id, headers)

        with _open(client.app) as session:
            with pytest.raises(AppError) as cross:
                _trusted_link(
                    session,
                    owner=owner,
                    material_id=material_id,
                    property_id=cross_property,
                    task_id=uuid.uuid4(),
                )
            assert cross.value.code == "OVERREACH"

            with pytest.raises(AppError) as foreign_property:
                _trusted_link(
                    session,
                    owner=owner,
                    material_id=material_id,
                    property_id=other_property,
                    task_id=uuid.uuid4(),
                )
            assert foreign_property.value.code == "OVERREACH"

            with pytest.raises(AppError) as foreign_material:
                _trusted_link(
                    session,
                    owner=other,
                    material_id=material_id,
                    property_id=property_id,
                    task_id=uuid.uuid4(),
                )
            assert foreign_material.value.code == "OVERREACH"


def test_trusted_verification_link_rejects_tombstone_and_unlinks_on_delete(
    tmp_path: Path,
) -> None:
    with _api(tmp_path) as client:
        owner = _register(client)
        _plan_id, property_id = _seed_app(client.app, owner)
        headers = _csrf(client, owner)
        material_id = _trusted_material(client, property_id, headers)
        task_id = uuid.uuid4()

        with _open(client.app) as session:
            _trusted_link(
                session,
                owner=owner,
                material_id=material_id,
                property_id=property_id,
                task_id=task_id,
            )
            session.commit()

        deleted = client.delete(f"/api/v1/materials/{material_id}", headers=headers)
        assert deleted.status_code == 204, deleted.text
        with _open(client.app) as session:
            remaining = [
                link
                for link in list_active_links(session, material_id)
                if link.target_type == "verification_task"
            ]
            assert remaining == []
            with pytest.raises(AppError) as tombstoned:
                _trusted_link(
                    session,
                    owner=owner,
                    material_id=material_id,
                    property_id=property_id,
                    task_id=uuid.uuid4(),
                )
            assert tombstoned.value.code == "OVERREACH"
