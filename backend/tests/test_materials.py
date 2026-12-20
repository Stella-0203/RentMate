"""M04 material and link checks against the local PostgreSQL database."""

import io
import logging
import os
import uuid
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.settings import Settings
from app.db.session import (
    commit_or_compensate,
    create_db_engine,
    create_session_factory,
    register_storage_compensation,
)
from app.main import create_app
from app.modules.agent.jobs import enqueue, register_handler
from app.modules.archive.files import UploadRejected, check_upload
from app.modules.archive.models import Material, MaterialLink
from app.modules.archive.repo import (
    get_material,
    insert_link,
    insert_material,
    list_active_links,
    list_materials_for_plan,
    tombstone_material,
    unlink_active,
)
from app.modules.archive.service import (
    cleanup_enqueue_key,
    delete_material,
    upload_text,
)
from app.modules.identity.models import User
from app.modules.identity.passwords import hash_password
from app.modules.identity.schemas import CurrentUser
from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property
from app.ports.storage import LocalStorage
from app.worker_main import register_worker_handlers, run_iteration

_PASSWORD = "demo12345"
_PNG = b"\x89PNG\r\n\x1a\nrest"
_JPEG = b"\xff\xd8\xffrest"


@pytest.fixture
def db() -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(os.environ["DATABASE_URL"])
    factory = create_session_factory(engine)
    _purge_factory(factory)
    try:
        yield factory
    finally:
        _purge_factory(factory)
        engine.dispose()


def test_repository_creates_lists_and_tombstones(db: sessionmaker[Session]) -> None:
    user_id, plan_id, _property_id = _seed(db)
    with _tx(db) as session:
        material = insert_material(session, _text_material(plan_id, user_id, "alpha"))
        material_id = material.id
    with _tx(db) as session:
        found = get_material(session, material_id)
        assert found is not None
        assert found.content_text == "alpha"
        rows, total = list_materials_for_plan(session, plan_id, limit=20, offset=0)
        assert total == 1
        assert rows[0].id == material_id
        deleted_at = datetime.now(timezone.utc)
        assert tombstone_material(session, material_id, deleted_at) is True
        assert tombstone_material(session, material_id, deleted_at) is False
    with _tx(db) as session:
        stored = get_material(session, material_id)
        assert stored is not None
        assert stored.deleted_at is not None
        assert stored.content_text is None
        assert stored.parsed_text is None
        assert stored.storage_key is None


def test_repository_link_is_unique_while_active_and_can_be_unlinked(db: sessionmaker[Session]) -> None:
    user_id, plan_id, property_id = _seed(db)
    with _tx(db) as session:
        material = insert_material(session, _text_material(plan_id, user_id, "linked"))
        link = insert_link(
            session,
            MaterialLink(
                material_id=material.id,
                target_type="property",
                target_id=property_id,
                linked_by=user_id,
            ),
        )
        material_id = material.id
        link_id = link.id
    with _tx(db) as session:
        active = list_active_links(session, material_id)
        assert [item.id for item in active] == [link_id]
        try:
            insert_link(
                session,
                MaterialLink(
                    material_id=material_id,
                    target_type="property",
                    target_id=property_id,
                    linked_by=user_id,
                ),
            )
            raise AssertionError("duplicate active link was accepted")
        except IntegrityError:
            session.rollback()
    with _tx(db) as session:
        assert unlink_active(session, material_id, "property", property_id, datetime.now(timezone.utc))
        assert list_active_links(session, material_id) == []
        kept = session.get(MaterialLink, link_id)
        assert kept is not None
        assert kept.unlinked_at is not None


def test_text_upload_enqueues_extract_and_failed_parse_keeps_the_file(
    db: sessionmaker[Session], tmp_path: Path
) -> None:
    user_id, _plan_id, property_id = _seed(db)
    user = _current(user_id)
    storage = LocalStorage(tmp_path)
    settings = _settings(tmp_path)
    with _tx(db) as session:
        material, job = upload_text(session, user, property_id, "  hello material  ")
        assert material.parse_status == "parsed"
        assert material.parsed_text == "hello material"
        assert job is not None
        assert job.task_type == "extract_material"
        assert job.replayed is False
        material_id = material.id
    with _tx(db) as session:
        stored = get_material(session, material_id)
        assert stored is not None
        jobs = _jobs(session, material_id, "extract_material")
        assert len(jobs) == 1
        assert jobs[0]["payload"]["property_id"] == str(property_id)

    def arm(key: str) -> None:
        del key

    with _tx(db) as session:
        failed, failed_job = _upload(
            session, storage, settings, user, property_id, "note.pdf", "application/pdf", b"%PDF-1.4\n", arm
        )
        assert failed.parse_status == "parse_failed"
        assert failed.parse_error
        assert failed_job is None
        assert storage.read_bytes(failed.storage_key or "") == b"%PDF-1.4\n"
        assert _jobs(session, failed.id, "extract_material") == []


def test_blank_text_file_upload_is_parse_failed_without_extract_job(
    tmp_path: Path,
) -> None:
    with _api(tmp_path) as client:
        owner = _register(client)
        _plan_id, property_id = _seed_app(client.app, owner)
        headers = _csrf(client, owner)

        empty = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("empty.txt", b"", "text/plain")},
            headers=headers,
        )
        assert empty.status_code == 415
        assert empty.json()["code"] == "UNSUPPORTED_FORMAT"

        for filename, payload in (
            ("spaces.txt", b"   "),
            ("newline.txt", b"\n"),
            ("mixed.txt", b" \r\n\t \n"),
        ):
            response = client.post(
                f"/api/v1/properties/{property_id}/materials",
                files={"file": (filename, payload, "text/plain")},
                headers=headers,
            )
            assert response.status_code == 202, response.text
            body = response.json()
            assert body["material"]["parse_status"] == "parse_failed"
            assert body["material"]["parse_error"]
            assert body["job"] is None
            material_id = uuid.UUID(body["material"]["id"])
            content = client.get(f"/api/v1/materials/{material_id}/content", headers=headers)
            assert content.status_code == 200
            assert content.content == payload
            with _open(client.app) as session:
                stored = get_material(session, material_id)
                assert stored is not None
                assert stored.parse_status == "parse_failed"
                assert stored.parsed_text is None
                assert _jobs(session, material_id, "extract_material") == []


def test_text_file_upload_parses_normal_and_padded_text(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        owner = _register(client)
        _plan_id, property_id = _seed_app(client.app, owner)
        headers = _csrf(client, owner)

        for filename, payload, expected_text in (
            ("normal.txt", b"normal text", "normal text"),
            ("padded.txt", b"  padded text\n", "  padded text\n"),
        ):
            response = client.post(
                f"/api/v1/properties/{property_id}/materials",
                files={"file": (filename, payload, "text/plain")},
                headers=headers,
            )
            assert response.status_code == 202, response.text
            body = response.json()
            assert body["material"]["parse_status"] == "parsed"
            assert body["material"]["parse_error"] is None
            assert body["job"] is not None
            assert body["job"]["task_type"] == "extract_material"
            material_id = uuid.UUID(body["material"]["id"])
            with _open(client.app) as session:
                stored = get_material(session, material_id)
                assert stored is not None
                assert stored.parsed_text == expected_text
                assert len(_jobs(session, material_id, "extract_material")) == 1


def test_blank_text_file_service_path_keeps_file_without_job(
    db: sessionmaker[Session], tmp_path: Path
) -> None:
    user_id, _plan_id, property_id = _seed(db)
    user = _current(user_id)
    storage = LocalStorage(tmp_path)
    settings = _settings(tmp_path)
    payload = b" \r\n\t "
    with _tx(db) as session:
        material, job = _upload(
            session,
            storage,
            settings,
            user,
            property_id,
            "blank.txt",
            "text/plain",
            payload,
            lambda _key: None,
        )
        assert material.parse_status == "parse_failed"
        assert material.parse_error
        assert material.parsed_text is None
        assert job is None
        assert storage.read_bytes(material.storage_key or "") == payload
        assert _jobs(session, material.id, "extract_material") == []


def test_delete_rolls_back_without_removing_the_file(db: sessionmaker[Session], tmp_path: Path) -> None:
    user_id, _plan_id, property_id = _seed(db)
    user = _current(user_id)
    storage = LocalStorage(tmp_path)
    settings = _settings(tmp_path)
    with _tx(db) as session:
        material, _job = _upload(
            session, storage, settings, user, property_id, "note.txt", "text/plain", b"keep me", lambda _key: None
        )
        material_id = material.id
        key = material.storage_key
    session = db()
    try:
        assert delete_material(session, user, material_id) == "first"
        session.rollback()
    finally:
        session.close()
    assert key is not None
    assert storage.read_bytes(key) == b"keep me"
    with _tx(db) as session:
        stored = get_material(session, material_id)
        assert stored is not None
        assert stored.deleted_at is None
        assert _jobs(session, material_id, "cleanup_material_file") == []


def test_committed_delete_is_cleaned_by_the_worker(db: sessionmaker[Session], tmp_path: Path) -> None:
    user_id, _plan_id, property_id = _seed(db)
    user = _current(user_id)
    storage = LocalStorage(tmp_path)
    settings = _settings(tmp_path)
    with _tx(db) as session:
        material, _job = _upload(
            session, storage, settings, user, property_id, "note.txt", "text/plain", b"remove me", lambda _key: None
        )
        material_id = material.id
        key = material.storage_key
        deleted = delete_material(session, user, material_id)
        assert deleted == "first"
        assert delete_material(session, user, material_id) == "repeat"
    assert key is not None
    assert storage.read_bytes(key) == b"remove me"
    with _tx(db) as session:
        stored = get_material(session, material_id)
        assert stored is not None
        assert stored.content_text is None
        assert stored.parsed_text is None
        assert stored.storage_key is None
        jobs = _jobs(session, material_id, "cleanup_material_file")
        assert len(jobs) == 1
        payload = jobs[0]["payload"]
        assert payload["storage_key"] == key
        assert jobs[0]["enqueue_key"] == cleanup_enqueue_key(material_id, stored.deleted_at)
        assert list_active_links(session, material_id) == []
    with _only_cleanup_job(db, material_id):
        register_worker_handlers(settings, db)
        now = datetime.now(timezone.utc)
        run_iteration(db, "worker-m04", now)
    assert not storage.resolve(key).exists()
    with _tx(db) as session:
        status = _jobs(session, material_id, "cleanup_material_file")[0]["status"]
    assert status == "succeeded"


def test_cleanup_failure_reaches_needs_manual(db: sessionmaker[Session], tmp_path: Path) -> None:
    user_id, _plan_id, property_id = _seed(db)
    user = _current(user_id)
    storage = LocalStorage(tmp_path)
    settings = _settings(tmp_path)
    with _tx(db) as session:
        material, _job = _upload(
            session, storage, settings, user, property_id, "note.txt", "text/plain", b"stuck", lambda _key: None
        )
        material_id = material.id
        delete_material(session, user, material_id)
    with _only_cleanup_job(db, material_id):
        def explode(_payload: dict) -> None:
            raise OSError("disk")

        register_handler("cleanup_material_file", explode)
        now = datetime.now(timezone.utc)
        run_iteration(db, "worker-m04", now)
        run_iteration(db, "worker-m04", now + timedelta(seconds=31))
        run_iteration(db, "worker-m04", now + timedelta(seconds=31 + 61))
    with _tx(db) as session:
        job = _jobs(session, material_id, "cleanup_material_file")[0]
    assert job["status"] == "needs_manual"
    assert job["attempt"] == 3


def test_cleanup_rechecks_tombstone_before_deleting_a_live_file(
    db: sessionmaker[Session], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """W3-C D-W3C-05: a stale cleanup job cannot delete a live material file."""
    user_id, _plan_id, property_id = _seed(db)
    user = _current(user_id)
    storage = LocalStorage(tmp_path)
    settings = _settings(tmp_path)
    with _tx(db) as session:
        material, _job = _upload(
            session,
            storage,
            settings,
            user,
            property_id,
            "live.txt",
            "text/plain",
            b"still live",
            lambda _key: None,
        )
        material_id = material.id
        key = material.storage_key
        assert key is not None
        enqueue(
            session,
            task_type="cleanup_material_file",
            target_type="material",
            target_id=material_id,
            user_id=user_id,
            enqueue_key="m04-cleanup-live-target",
            payload={"material_id": str(material_id), "storage_key": key},
        )

    register_worker_handlers(settings, db)
    with caplog.at_level(logging.WARNING, logger="rentmate.worker"):
        run_iteration(db, "worker-m04", datetime.now(timezone.utc))

    assert storage.read_bytes(key) == b"still live"
    with _tx(db) as session:
        job = _jobs(session, material_id, "cleanup_material_file")[0]
    assert job["status"] == "needs_manual"
    assert job["attempt"] == 1
    assert any(
        "cleanup job failed" in record.message and "terminal=True" in record.message
        for record in caplog.records
    )


def test_commit_failure_removes_the_new_file(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)
    key = f"{uuid.uuid4()}/orphan.txt"
    storage.write_bytes(key, b"orphan")
    request = SimpleNamespace(state=SimpleNamespace())
    register_storage_compensation(request, storage.delete, key)

    class Broken:
        def commit(self) -> None:
            raise RuntimeError("db commit failed")

        def rollback(self) -> None:
            return None

    with pytest.raises(RuntimeError, match="db commit failed"):
        commit_or_compensate(Broken(), request)
    assert not storage.resolve(key).exists()


def test_check_upload_rejects_bad_files() -> None:
    limit = 8
    with pytest.raises(UploadRejected) as empty:
        check_upload("a.txt", "text/plain", b"", limit)
    assert empty.value.code == "UNSUPPORTED_FORMAT"
    with pytest.raises(UploadRejected) as huge:
        check_upload("a.txt", "text/plain", b"0123456789", limit)
    assert huge.value.code == "PAYLOAD_TOO_LARGE"
    with pytest.raises(UploadRejected) as kind:
        check_upload("a.exe", "application/octet-stream", b"hello", 100)
    assert kind.value.code == "UNSUPPORTED_FORMAT"
    with pytest.raises(UploadRejected) as mime:
        check_upload("a.txt", "image/png", b"hello", 100)
    assert mime.value.code == "UNSUPPORTED_FORMAT"
    with pytest.raises(UploadRejected) as magic:
        check_upload("a.png", "image/png", b"not-a-png", 100)
    assert magic.value.code == "UNSUPPORTED_FORMAT"
    with pytest.raises(UploadRejected) as escaped:
        check_upload("../a.txt", "text/plain", b"hello", 100)
    assert escaped.value.code == "VALIDATION_FAILED"
    assert check_upload("a.txt", "text/plain", b"hello", 100)[0] == "text"
    assert check_upload("a.md", "text/plain", b"# hi", 100)[0] == "text"
    assert check_upload("a.png", "image/png", _PNG, 100)[0] == "image"
    assert check_upload("a.jpg", "image/jpeg", _JPEG, 100)[0] == "image"


def test_pasted_text_accepts_display_filename_and_keeps_default(tmp_path: Path) -> None:
    """E3: optional original_filename is persisted as the display title."""
    with _api(tmp_path) as client:
        owner = _register(client)
        _plan_id, property_id = _seed_app(client.app, owner)
        headers = _csrf(client, owner)
        named = client.post(
            f"/api/v1/properties/{property_id}/materials",
            json={"content_text": "中介聊天记录", "original_filename": "中介聊天.txt"},
            headers=headers,
        )
        assert named.status_code == 202, named.text
        assert named.json()["material"]["original_filename"] == "中介聊天.txt"

        default = client.post(
            f"/api/v1/properties/{property_id}/materials",
            json={"content_text": "未命名文本"},
            headers=headers,
        )
        assert default.status_code == 202, default.text
        assert default.json()["material"]["original_filename"] == "paste.txt"

        too_long = client.post(
            f"/api/v1/properties/{property_id}/materials",
            json={"content_text": "x", "original_filename": "n" * 201},
            headers=headers,
        )
        assert too_long.status_code == 422
        assert too_long.json()["code"] == "VALIDATION_FAILED"


def test_material_api_and_openapi(tmp_path: Path) -> None:
    with _api(tmp_path, max_upload_mb=1) as client:
        spec = client.get("/openapi.json").json()
        paths = spec["paths"]
        assert "/api/v1/properties/{pid}/materials" in paths
        assert set(paths["/api/v1/properties/{pid}/materials"]) >= {"get", "post"}
        for path in (
            "/api/v1/materials/{mid}",
            "/api/v1/materials/{mid}/content",
            "/api/v1/materials/{mid}/impact",
            "/api/v1/materials/{mid}/extract",
            "/api/v1/materials/{mid}/links",
            "/api/v1/materials/{mid}/links/{target_type}/{target_id}",
        ):
            assert path in paths
        # MAT-08 lists the candidate information items of one material (not claims).
        claims_get = paths["/api/v1/materials/{mid}/claims"]["get"]
        claims_schema = claims_get["responses"]["200"]["content"]["application/json"]["schema"]
        assert claims_schema["$ref"] == "#/components/schemas/MaterialClaims"
        claims_items = spec["components"]["schemas"]["MaterialClaims"]["properties"]["items"]
        assert claims_items["type"] == "array"
        assert claims_items["items"]["$ref"] == "#/components/schemas/ItemDTO"
        extract_post = paths["/api/v1/materials/{mid}/extract"]["post"]
        extract_body = extract_post["requestBody"]
        assert not extract_body.get("required", False)
        body_schema = extract_body["content"]["application/json"]["schema"]
        if "anyOf" in body_schema:
            ref = next(item["$ref"] for item in body_schema["anyOf"] if "$ref" in item)
            body_schema = spec["components"]["schemas"][ref.rsplit("/", 1)[-1]]
        assert body_schema["additionalProperties"] is False
        assert "property_id" in body_schema["properties"]

        denied = client.get(f"/api/v1/properties/{uuid.uuid4()}/materials")
        assert denied.status_code == 401
        assert denied.json()["code"] == "AUTH_REQUIRED"

        owner = _register(client)
        other = _register(client)
        plan_id, property_id = _seed_app(client.app, owner)
        _other_plan, other_property = _seed_app(client.app, other)
        extra_property = _extra_property(client.app, plan_id)
        headers = _csrf(client, owner)

        pasted = client.post(
            f"/api/v1/properties/{property_id}/materials",
            json={"content_text": "pasted note"},
            headers=headers,
        )
        assert pasted.status_code == 202
        pasted_body = pasted.json()
        assert pasted_body["job"]["task_type"] == "extract_material"
        assert pasted_body["material"]["parse_status"] == "parsed"
        assert "storage_key" not in pasted.text
        assert str(tmp_path) not in pasted.text
        material_id = pasted_body["material"]["id"]

        uploaded = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("note.txt", b"file note", "text/plain")},
            headers=headers,
        )
        assert uploaded.status_code == 202
        file_id = uploaded.json()["material"]["id"]
        markdown = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("note.md", b"# title", "text/plain")},
            headers=headers,
        )
        assert markdown.status_code == 202
        assert markdown.json()["material"]["parse_status"] == "parsed"

        listed = client.get(f"/api/v1/properties/{property_id}/materials", headers=headers)
        assert listed.status_code == 200
        assert listed.json()["total"] == 3
        assert "storage_key" not in listed.text

        foreign = client.get(f"/api/v1/materials/{material_id}", headers=_csrf(client, other))
        assert foreign.status_code == 404
        assert foreign.json()["code"] == "OVERREACH"
        headers = _csrf(client, owner)

        detail = client.get(f"/api/v1/materials/{material_id}", headers=headers)
        assert detail.status_code == 200
        assert detail.json()["original_filename"] == "paste.txt"
        content = client.get(f"/api/v1/materials/{file_id}/content", headers=headers)
        assert content.status_code == 200
        assert content.content == b"file note"

        bad_type = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("note.exe", b"hello", "application/octet-stream")},
            headers=headers,
        )
        assert bad_type.status_code == 415
        assert bad_type.json()["code"] == "UNSUPPORTED_FORMAT"
        mismatch = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("note.txt", b"hello", "image/png")},
            headers=headers,
        )
        assert mismatch.status_code == 415
        bad_magic = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("note.png", b"not-a-png", "image/png")},
            headers=headers,
        )
        assert bad_magic.status_code == 415
        empty = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("note.txt", b"", "text/plain")},
            headers=headers,
        )
        assert empty.status_code == 415
        escaped = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("../note.txt", b"hello", "text/plain")},
            headers=headers,
        )
        assert escaped.status_code == 422
        assert escaped.json()["code"] == "VALIDATION_FAILED"
        huge = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("note.txt", b"x" * (1024 * 1024 + 1), "text/plain")},
            headers=headers,
        )
        assert huge.status_code == 413
        assert huge.json()["code"] == "PAYLOAD_TOO_LARGE"

        pdf = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("note.pdf", b"%PDF-1.4\n", "application/pdf")},
            headers=headers,
        )
        assert pdf.status_code == 202
        assert pdf.json()["material"]["parse_status"] == "parse_failed"
        assert pdf.json()["job"] is None
        word = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("note.docx", _docx_bytes(), _DOCX_MIME)},
            headers=headers,
        )
        assert word.status_code == 202
        assert word.json()["material"]["parse_status"] == "parse_failed"
        bad_word = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("note.docx", b"not-a-zip", _DOCX_MIME)},
            headers=headers,
        )
        assert bad_word.status_code == 415

        image = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("note.png", _PNG, "image/png")},
            headers=headers,
        )
        assert image.status_code == 202
        assert image.json()["job"] is None
        assert image.json()["material"]["parse_status"] == "stored"
        assert image.json()["material"]["parse_error"] is None
        assert "storage_key" not in image.text

        missing_target = client.post(
            f"/api/v1/materials/{file_id}/links",
            json={"target_type": "property", "target_id": str(uuid.uuid4())},
            headers=headers,
        )
        assert missing_target.status_code == 404
        other_plan = client.post(
            f"/api/v1/materials/{file_id}/links",
            json={"target_type": "property", "target_id": str(other_property)},
            headers=headers,
        )
        assert other_plan.status_code == 404
        for target_type in (
            "communication",
            "viewing_record",
            "viewing_observation",
            "verification_task",
            "issue",
        ):
            blocked = client.post(
                f"/api/v1/materials/{file_id}/links",
                json={"target_type": target_type, "target_id": str(uuid.uuid4())},
                headers=headers,
            )
            assert blocked.status_code == 404
            assert blocked.json()["code"] == "OVERREACH"
        linked = client.post(
            f"/api/v1/materials/{file_id}/links",
            json={"target_type": "property", "target_id": str(extra_property)},
            headers=headers,
        )
        assert linked.status_code == 201
        duplicate = client.post(
            f"/api/v1/materials/{file_id}/links",
            json={"target_type": "property", "target_id": str(extra_property)},
            headers=headers,
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["code"] == "STATE_ILLEGAL"
        impact = client.get(f"/api/v1/materials/{file_id}/impact", headers=headers)
        assert impact.status_code == 200
        assert impact.json()["affected_items"] == {"will_clear": 0, "will_keep": 0}
        assert impact.json()["will_clear_assertions"] == 0
        assert impact.json()["links"][0]["label"]
        removed = client.delete(
            f"/api/v1/materials/{file_id}/links/property/{extra_property}",
            headers=headers,
        )
        assert removed.status_code == 204

        with _open(client.app) as session:
            # W3-A: the upload-created extract job is active. Make it terminal
            # before exercising a manual reextract and its replay.
            session.execute(
                text(
                    "UPDATE agent_jobs SET status='succeeded', finished_at=now(), "
                    "worker_id=NULL, lease_expires_at=NULL "
                    "WHERE target_id=:material_id AND task_type='extract_material' "
                    "AND status='queued'"
                ),
                {"material_id": uuid.UUID(material_id)},
            )
            session.commit()

        again = client.post(
            f"/api/v1/materials/{material_id}/extract",
            headers={**headers, "Idempotency-Key": "again-1"},
        )
        assert again.status_code == 202
        assert again.json()["replayed"] is False
        replay = client.post(
            f"/api/v1/materials/{material_id}/extract",
            headers={**headers, "Idempotency-Key": "again-1"},
        )
        assert replay.status_code == 200
        assert replay.json()["replayed"] is True
        assert replay.json()["job_id"] == again.json()["job_id"]

        no_csrf = client.delete(f"/api/v1/materials/{material_id}")
        assert no_csrf.status_code == 403
        assert no_csrf.json()["code"] == "CSRF_INVALID"
        first_delete = client.delete(f"/api/v1/materials/{material_id}", headers=headers)
        assert first_delete.status_code == 204
        with _open(client.app) as session:
            cleanup_jobs = _jobs(session, uuid.UUID(material_id), "cleanup_material_file")
        assert len(cleanup_jobs) == 1
        assert cleanup_jobs[0]["payload"]["storage_key"] is None
        second_delete = client.delete(f"/api/v1/materials/{material_id}", headers=headers)
        assert second_delete.status_code == 204
        gone = client.get(f"/api/v1/materials/{material_id}/content", headers=headers)
        assert gone.status_code == 404
        assert gone.json()["code"] == "NOT_FOUND"
        still = client.get(f"/api/v1/materials/{material_id}/impact", headers=headers)
        assert still.status_code == 200
        assert plan_id


def test_image_upload_saves_without_parsing_or_extracting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def reject_parse(*_args, **_kwargs):
        raise AssertionError("image upload must not parse")

    monkeypatch.setattr("app.modules.archive.service.parse_text", reject_parse)
    with _api(tmp_path) as client:
        owner = _register(client)
        _plan_id, property_id = _seed_app(client.app, owner)
        extra = _extra_property(client.app, _plan_id)
        headers = _csrf(client, owner)
        uploaded = {}
        for name, body, mime in (("room.png", _PNG, "image/png"), ("room.jpg", _JPEG, "image/jpeg")):
            response = client.post(
                f"/api/v1/properties/{property_id}/materials",
                files={"file": (name, body, mime)},
                headers=headers,
            )
            assert response.status_code == 202
            payload = response.json()
            assert payload["job"] is None
            assert payload["material"]["parse_status"] == "stored"
            assert payload["material"]["parse_error"] is None
            uploaded[name] = (payload["material"]["id"], body)
        unsupported = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("room.gif", b"GIF89a", "image/gif")},
            headers=headers,
        )
        assert unsupported.status_code == 415
        assert unsupported.json()["code"] == "UNSUPPORTED_FORMAT"

        png_id, png_body = uploaded["room.png"]
        detail = client.get(f"/api/v1/materials/{png_id}", headers=headers)
        assert detail.status_code == 200
        assert detail.json()["parse_status"] == "stored"
        assert detail.json()["parse_error"] is None
        assert detail.json()["latest_job"] is None
        content = client.get(f"/api/v1/materials/{png_id}/content", headers=headers)
        assert content.status_code == 200
        assert content.content == png_body
        with _open(client.app) as session:
            stored = get_material(session, uuid.UUID(png_id))
            assert stored is not None
            assert stored.material_type == "image"
            assert stored.parse_status == "stored"
            assert stored.parse_error is None
            assert stored.parsed_text is None
            assert stored.storage_key is not None
            assert LocalStorage(tmp_path / "uploads").read_bytes(stored.storage_key) == png_body
            assert _jobs(session, stored.id, "extract_material") == []
        blocked = client.post(
            f"/api/v1/materials/{png_id}/extract",
            headers={**headers, "Idempotency-Key": "image-extract"},
        )
        assert blocked.status_code == 409
        assert blocked.json()["code"] == "STATE_ILLEGAL"
        assert blocked.json()["message"] == "仅保存，暂不解析"
        with _open(client.app) as session:
            assert _jobs(session, uuid.UUID(png_id), "extract_material") == []
        linked = client.post(
            f"/api/v1/materials/{png_id}/links",
            json={"target_type": "property", "target_id": str(extra)},
            headers=headers,
        )
        assert linked.status_code == 201
        removed = client.delete(f"/api/v1/materials/{png_id}", headers=headers)
        assert removed.status_code == 204
        gone = client.get(f"/api/v1/materials/{png_id}/content", headers=headers)
        assert gone.status_code == 404
        with _open(client.app) as session:
            stored = get_material(session, uuid.UUID(png_id))
            assert stored is not None and stored.deleted_at is not None
            assert list_active_links(session, stored.id) == []
            jobs = _jobs(session, stored.id, "cleanup_material_file")
            assert len(jobs) == 1
            assert jobs[0]["payload"]["storage_key"]


def test_link_create_and_drop_commit_fails_without_false_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _api(tmp_path) as client:
        owner = _register(client)
        plan_id, property_id = _seed_app(client.app, owner)
        extra = _extra_property(client.app, plan_id)
        headers = _csrf(client, owner)
        uploaded = client.post(
            f"/api/v1/properties/{property_id}/materials",
            json={"content_text": "link commit material"},
            headers=headers,
        )
        assert uploaded.status_code == 202
        material_id = uuid.UUID(uploaded.json()["material"]["id"])
        original = Session.commit
        armed = {"on": False}

        def commit(self: Session) -> None:
            if armed["on"]:
                raise RuntimeError("db commit failed")
            original(self)

        monkeypatch.setattr(Session, "commit", commit)
        armed["on"] = True
        failed = client.post(
            f"/api/v1/materials/{material_id}/links",
            json={"target_type": "property", "target_id": str(extra)},
            headers=headers,
        )
        assert failed.status_code == 500
        assert failed.json()["code"] == "INTERNAL_ERROR"
        armed["on"] = False
        with _open(client.app) as session:
            assert session.execute(
                text(
                    "SELECT count(*) FROM material_links WHERE material_id=:mid "
                    "AND target_type='property' AND target_id=:tid AND unlinked_at IS NULL"
                ),
                {"mid": material_id, "tid": extra},
            ).scalar_one() == 0

        linked = client.post(
            f"/api/v1/materials/{material_id}/links",
            json={"target_type": "property", "target_id": str(extra)},
            headers=headers,
        )
        assert linked.status_code == 201
        armed["on"] = True
        failed_drop = client.delete(
            f"/api/v1/materials/{material_id}/links/property/{extra}",
            headers=headers,
        )
        assert failed_drop.status_code == 500
        assert failed_drop.json()["code"] == "INTERNAL_ERROR"
        armed["on"] = False
        with _open(client.app) as session:
            assert session.execute(
                text(
                    "SELECT count(*) FROM material_links WHERE material_id=:mid "
                    "AND target_type='property' AND target_id=:tid AND unlinked_at IS NULL"
                ),
                {"mid": material_id, "tid": extra},
            ).scalar_one() == 1


def test_image_commit_failure_removes_the_new_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _api(tmp_path) as client:
        owner = _register(client)
        _plan_id, property_id = _seed_app(client.app, owner)
        headers = _csrf(client, owner)
        original = Session.commit
        armed = {"on": False}

        def commit(self: Session) -> None:
            if armed["on"]:
                raise RuntimeError("db commit failed")
            original(self)

        monkeypatch.setattr(Session, "commit", commit)
        armed["on"] = True
        failed = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("room.png", _PNG, "image/png")},
            headers=headers,
        )
        assert failed.status_code == 500
        assert failed.json()["code"] == "INTERNAL_ERROR"
        assert "db commit failed" not in failed.text
        armed["on"] = False
        files = [path for path in Path(client.app.state.settings.storage_path).rglob("*") if path.is_file()]
        assert files == []


def test_api_commit_failure_compensates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _api(tmp_path) as client:
        owner = _register(client)
        _plan_id, property_id = _seed_app(client.app, owner)
        headers = _csrf(client, owner)
        original = Session.commit
        armed = {"on": False}

        def commit(self: Session) -> None:
            if armed["on"]:
                raise RuntimeError("db commit failed")
            original(self)

        monkeypatch.setattr(Session, "commit", commit)
        armed["on"] = True
        failed = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("note.txt", b"compensate", "text/plain")},
            headers=headers,
        )
        assert failed.status_code == 500
        assert failed.json()["code"] == "INTERNAL_ERROR"
        assert "db commit failed" not in failed.text
        armed["on"] = False
        stored = list(Path(client.app.state.settings.storage_path).rglob("*"))
        files = [path for path in stored if path.is_file()]
        assert files == []
        with _open(client.app) as session:
            count = session.execute(text("SELECT count(*) FROM materials WHERE title = 'note.txt'")).scalar_one()
        assert count == 0


def test_api_database_write_failure_compensates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _api(tmp_path) as client:
        owner = _register(client)
        _plan_id, property_id = _seed_app(client.app, owner)
        headers = _csrf(client, owner)

        def broken(*_args, **_kwargs):
            raise RuntimeError("db write failed")

        monkeypatch.setattr("app.modules.archive.service.insert_material", broken)
        failed = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("note.txt", b"compensate-write", "text/plain")},
            headers=headers,
        )
        assert failed.status_code == 500
        assert failed.json()["code"] == "INTERNAL_ERROR"
        assert "db write failed" not in failed.text
        stored = [path for path in Path(client.app.state.settings.storage_path).rglob("*") if path.is_file()]
        assert stored == []
        with _open(client.app) as session:
            count = session.execute(text("SELECT count(*) FROM materials WHERE title = 'note.txt'")).scalar_one()
        assert count == 0


_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _docx_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", "<document/>")
    return buffer.getvalue()


def _upload(session, storage, settings, user, property_id, filename, declared, data, arm):
    from app.modules.archive.service import upload_file

    return upload_file(session, storage, settings, user, property_id, filename, declared, data, arm)


def _settings(root: Path) -> Settings:
    return Settings(
        _env_file=None,
        database_url=os.environ["DATABASE_URL"],
        storage_dir=str(root),
        llm_enabled=False,
    )


def _current(user_id: uuid.UUID) -> CurrentUser:
    return CurrentUser(
        id=user_id,
        email="m04-direct@example.com",
        display_name="Stella",
        role="user",
        created_at=datetime.now(timezone.utc),
    )


def _text_material(plan_id: uuid.UUID, user_id: uuid.UUID, content: str) -> Material:
    return Material(
        plan_id=plan_id,
        title="note.txt",
        material_type="text",
        origin="upload",
        content_text=content,
        mime_type="text/plain",
        byte_size=len(content.encode()),
        parse_status="parsed",
        uploaded_by=user_id,
    )


def _seed(factory: sessionmaker[Session]) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    with _tx(factory) as session:
        user = User(
            email=f"m04-repo-{uuid.uuid4().hex}@example.com",
            password_hash=hash_password(_PASSWORD),
            display_name="Stella",
        )
        session.add(user)
        session.flush()
        plan = RentalPlan(user_id=user.id, name="plan")
        session.add(plan)
        session.flush()
        prop = Property(plan_id=plan.id, name="room")
        session.add(prop)
        session.flush()
        return user.id, plan.id, prop.id


def _jobs(session: Session, material_id: uuid.UUID, task_type: str) -> list[dict]:
    rows = session.execute(
        text(
            """
            SELECT status, attempt, enqueue_key, payload
            FROM agent_jobs
            WHERE target_id = :material_id AND task_type = :task_type
            ORDER BY created_at
            """
        ),
        {"material_id": material_id, "task_type": task_type},
    ).mappings()
    return [dict(row) for row in rows]


@contextmanager
def _only_cleanup_job(factory: sessionmaker[Session], material_id: uuid.UUID) -> Iterator[None]:
    with _tx(factory) as session:
        rows = session.execute(
            text(
                """
                SELECT id, next_attempt_at
                FROM agent_jobs
                WHERE task_type = 'cleanup_material_file'
                  AND status = 'queued'
                  AND target_id <> :material_id
                """
            ),
            {"material_id": material_id},
        ).all()
        session.execute(
            text(
                """
                UPDATE agent_jobs
                SET next_attempt_at = TIMESTAMPTZ '2099-01-01 00:00:00+00'
                WHERE task_type = 'cleanup_material_file'
                  AND status = 'queued'
                  AND target_id <> :material_id
                """
            ),
            {"material_id": material_id},
        )
    try:
        yield
    finally:
        with _tx(factory) as session:
            for job_id, next_attempt_at in rows:
                session.execute(
                    text("UPDATE agent_jobs SET next_attempt_at = :next_attempt_at WHERE id = :id"),
                    {"id": job_id, "next_attempt_at": next_attempt_at},
                )


@contextmanager
def _tx(factory: sessionmaker[Session]) -> Iterator[Session]:
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _purge_factory(factory: sessionmaker[Session]) -> None:
    session = factory()
    try:
        _purge(session)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _purge(session: Session) -> None:
    session.execute(
        text(
            """
            DELETE FROM agent_jobs
            WHERE user_id IN (SELECT id FROM users WHERE email ILIKE 'm04-%@example.com')
            """
        )
    )
    session.execute(
        text(
            """
            DELETE FROM material_links
            WHERE material_id IN (
                SELECT id FROM materials
                WHERE uploaded_by IN (SELECT id FROM users WHERE email ILIKE 'm04-%@example.com')
            )
            """
        )
    )
    session.execute(
        text(
            """
            DELETE FROM materials
            WHERE uploaded_by IN (SELECT id FROM users WHERE email ILIKE 'm04-%@example.com')
            """
        )
    )
    session.execute(text("SET LOCAL rentmate.history_maintenance = 'on'"))
    session.execute(
        text(
            """
            DELETE FROM issue_links
            WHERE issue_id IN (
                SELECT id FROM issues WHERE property_id IN (
                    SELECT id FROM properties WHERE plan_id IN (
                        SELECT id FROM rental_plans
                        WHERE user_id IN (SELECT id FROM users WHERE email ILIKE 'm04-%@example.com')
                    )
                )
            )
            """
        )
    )
    session.execute(
        text(
            """
            DELETE FROM issue_logs
            WHERE issue_id IN (
                SELECT id FROM issues WHERE property_id IN (
                    SELECT id FROM properties WHERE plan_id IN (
                        SELECT id FROM rental_plans
                        WHERE user_id IN (SELECT id FROM users WHERE email ILIKE 'm04-%@example.com')
                    )
                )
            )
            """
        )
    )
    session.execute(
        text(
            """
            DELETE FROM issues
            WHERE property_id IN (
                SELECT id FROM properties WHERE plan_id IN (
                    SELECT id FROM rental_plans
                    WHERE user_id IN (SELECT id FROM users WHERE email ILIKE 'm04-%@example.com')
                )
            )
            """
        )
    )
    session.execute(
        text(
            """
            DELETE FROM viewing_observations
            WHERE viewing_record_id IN (
                SELECT id FROM viewing_records WHERE property_id IN (
                    SELECT id FROM properties WHERE plan_id IN (
                        SELECT id FROM rental_plans
                        WHERE user_id IN (SELECT id FROM users WHERE email ILIKE 'm04-%@example.com')
                    )
                )
            )
            """
        )
    )
    session.execute(
        text(
            """
            DELETE FROM viewing_records
            WHERE property_id IN (
                SELECT id FROM properties WHERE plan_id IN (
                    SELECT id FROM rental_plans
                    WHERE user_id IN (SELECT id FROM users WHERE email ILIKE 'm04-%@example.com')
                )
            )
            """
        )
    )
    session.execute(
        text(
            """
            DELETE FROM properties
            WHERE plan_id IN (
                SELECT id FROM rental_plans
                WHERE user_id IN (SELECT id FROM users WHERE email ILIKE 'm04-%@example.com')
            )
            """
        )
    )
    session.execute(
        text(
            """
            DELETE FROM requirements
            WHERE plan_id IN (
                SELECT id FROM rental_plans
                WHERE user_id IN (SELECT id FROM users WHERE email ILIKE 'm04-%@example.com')
            )
            """
        )
    )
    session.execute(
        text(
            """
            DELETE FROM rental_plans
            WHERE user_id IN (SELECT id FROM users WHERE email ILIKE 'm04-%@example.com')
            """
        )
    )
    session.execute(
        text(
            """
            DELETE FROM user_sessions
            WHERE user_id IN (SELECT id FROM users WHERE email ILIKE 'm04-%@example.com')
            """
        )
    )
    session.execute(text("DELETE FROM users WHERE email ILIKE 'm04-%@example.com'"))


@contextmanager
def _api(tmp_path: Path, **overrides: object) -> Iterator[TestClient]:
    values: dict[str, object] = {
        "database_url": os.environ["DATABASE_URL"],
        "storage_dir": str(tmp_path / "uploads"),
        "llm_enabled": False,
        "allow_register": True,
        "cookie_secure": False,
        "session_absolute_ttl_seconds": None,
        "session_idle_ttl_seconds": None,
    }
    values.update(overrides)
    application = create_app(Settings(_env_file=None, **values))
    with TestClient(application, headers={"Origin": "http://testserver"}) as client:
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


def _register(client: TestClient) -> uuid.UUID:
    email = f"m04-{uuid.uuid4().hex}@example.com"
    response = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": _PASSWORD, "display_name": "Stella"},
    )
    assert response.status_code == 200
    client.emails = getattr(client, "emails", {})
    client.emails[response.json()["id"]] = email
    return uuid.UUID(response.json()["id"])


def _csrf(client: TestClient, user_id: uuid.UUID) -> dict[str, str]:
    email = client.emails[str(user_id)]
    response = client.post("/api/v1/auth/login", json={"email": email, "password": _PASSWORD})
    assert response.status_code == 200
    token = client.cookies.get("csrf_token")
    assert token
    return {"x-csrf-token": token}


def _extra_property(app, plan_id: uuid.UUID) -> uuid.UUID:
    with _open(app) as session:
        prop = Property(plan_id=plan_id, name="extra")
        session.add(prop)
        session.commit()
        return prop.id


def _seed_app(app, user_id: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    with _open(app) as session:
        plan = RentalPlan(user_id=user_id, name="plan")
        session.add(plan)
        session.flush()
        prop = Property(plan_id=plan.id, name="room")
        session.add(prop)
        session.commit()
        return plan.id, prop.id


def test_reextract_multi_property_selection_and_fail_closed(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        owner = _register(client)
        _plan_id, property_id = _seed_app(client.app, owner)
        extra_property = _extra_property(client.app, _plan_id)
        headers = _csrf(client, owner)
        uploaded = client.post(
            f"/api/v1/properties/{property_id}/materials",
            json={"content_text": "multi property material"},
            headers=headers,
        )
        assert uploaded.status_code == 202, uploaded.text
        material_id = uuid.UUID(uploaded.json()["material"]["id"])
        linked = client.post(
            f"/api/v1/materials/{material_id}/links",
            json={"target_type": "property", "target_id": str(extra_property)},
            headers=headers,
        )
        assert linked.status_code == 201, linked.text
        with _open(client.app) as session:
            # W3-A: the upload-created extract job is active and, by D-W3-1,
            # blocks a second extract job. Complete the initial job so this
            # test can exercise the manual reextract selection rules.
            session.execute(
                text(
                    "UPDATE agent_jobs SET status='succeeded', finished_at=now(), "
                    "worker_id=NULL, lease_expires_at=NULL "
                    "WHERE target_id=:material_id AND task_type='extract_material' "
                    "AND status='queued'"
                ),
                {"material_id": material_id},
            )
            session.commit()
            before = len(_jobs(session, material_id, "extract_material"))

        no_property = client.post(
            f"/api/v1/materials/{material_id}/extract",
            headers={**headers, "Idempotency-Key": "m04-d3-no-property"},
        )
        assert no_property.status_code == 422
        assert no_property.json()["details"][0]["field"] == "property_id"
        with _open(client.app) as session:
            assert len(_jobs(session, material_id, "extract_material")) == before

        wrong = client.post(
            f"/api/v1/materials/{material_id}/extract",
            json={"property_id": str(uuid.uuid4())},
            headers={**headers, "Idempotency-Key": "m04-d3-wrong"},
        )
        assert wrong.status_code == 404
        with _open(client.app) as session:
            assert len(_jobs(session, material_id, "extract_material")) == before

        unexpected = client.post(
            f"/api/v1/materials/{material_id}/extract",
            json={"property_id": str(extra_property), "unexpected": True},
            headers={**headers, "Idempotency-Key": "m04-d3-extra-field"},
        )
        assert unexpected.status_code == 422
        with _open(client.app) as session:
            assert len(_jobs(session, material_id, "extract_material")) == before

        unlinked = _extra_property(client.app, _plan_id)
        not_linked = client.post(
            f"/api/v1/materials/{material_id}/extract",
            json={"property_id": str(unlinked)},
            headers={**headers, "Idempotency-Key": "m04-d3-not-linked"},
        )
        assert not_linked.status_code == 422
        with _open(client.app) as session:
            assert len(_jobs(session, material_id, "extract_material")) == before

        selected = client.post(
            f"/api/v1/materials/{material_id}/extract",
            json={"property_id": str(extra_property)},
            headers={**headers, "Idempotency-Key": "m04-d3-extra"},
        )
        assert selected.status_code == 202, selected.text
        with _open(client.app) as session:
            jobs = _jobs(session, material_id, "extract_material")
            assert len(jobs) == before + 1
            assert jobs[-1]["payload"]["property_id"] == str(extra_property)

        replay = client.post(
            f"/api/v1/materials/{material_id}/extract",
            json={"property_id": str(extra_property)},
            headers={**headers, "Idempotency-Key": "m04-d3-extra"},
        )
        assert replay.status_code == 200
        assert replay.json()["job_id"] == selected.json()["job_id"]
        mismatch = client.post(
            f"/api/v1/materials/{material_id}/extract",
            json={"property_id": str(property_id)},
            headers={**headers, "Idempotency-Key": "m04-d3-extra"},
        )
        assert mismatch.status_code == 422

        # The same Key must not be replayed onto a different material.
        second_upload = client.post(
            f"/api/v1/properties/{property_id}/materials",
            json={"content_text": "second material for key scope"},
            headers=headers,
        )
        assert second_upload.status_code == 202, second_upload.text
        second_material = uuid.UUID(second_upload.json()["material"]["id"])
        with _open(client.app) as session:
            session.execute(
                text(
                    "UPDATE agent_jobs SET status='succeeded', finished_at=now(), "
                    "worker_id=NULL, lease_expires_at=NULL "
                    "WHERE target_id=:material_id AND task_type='extract_material' "
                    "AND status='queued'"
                ),
                {"material_id": second_material},
            )
            session.commit()
        cross_material = client.post(
            f"/api/v1/materials/{second_material}/extract",
            headers={**headers, "Idempotency-Key": "m04-d3-extra"},
        )
        assert cross_material.status_code == 422
        assert cross_material.json()["details"] == [
            {"field": "Idempotency-Key", "issue": "mismatch"}
        ]
        with _open(client.app) as session:
            assert len(_jobs(session, second_material, "extract_material")) == 1
