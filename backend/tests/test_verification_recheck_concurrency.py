"""Deterministic two-session races around M08 active recheck."""

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.modules.verification import service
from app.shared.errors import AppError
from tests import _m08_support as support

_LOCAL = threading.local()


@pytest.fixture(scope="module", autouse=True)
def _tables():
    support.verify_m08_tables()
    yield


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _headers(key: str | None = None) -> dict[str, str]:
    values = dict(support.csrf_headers())
    if key is not None:
        values["Idempotency-Key"] = key
    return values


def _seed_property(client: TestClient) -> str:
    plan = client.post(
        "/api/v1/plans",
        json={"name": f"m08-api-plan-{uuid.uuid4().hex[:8]}"},
        headers=_headers(),
        cookies=support.csrf_cookies(),
    )
    assert plan.status_code == 201, plan.text
    prop = client.post(
        f"/api/v1/plans/{plan.json()['id']}/properties",
        json={"name": f"m08-race-{uuid.uuid4().hex[:8]}"},
        headers=_headers(),
        cookies=support.csrf_cookies(),
    )
    assert prop.status_code == 201, prop.text
    return prop.json()["id"]


def _material(client: TestClient, property_id: str) -> str:
    response = client.post(
        f"/api/v1/properties/{property_id}/materials",
        json={"content_text": "合同：月租金 4500 元"},
        headers=_headers(),
        cookies=support.csrf_cookies(),
    )
    assert response.status_code == 202, response.text
    return response.json()["material"]["id"]


def _task(client: TestClient, property_id: str, material_id: str, key: str):
    response = client.post(
        f"/api/v1/properties/{property_id}/verifications",
        json={"material_id": material_id},
        headers=_headers(key),
        cookies=support.csrf_cookies(),
    )
    assert response.status_code == 202, response.text
    return response.json()


def _archive_item(client: TestClient, property_id: str) -> str:
    response = client.post(
        f"/api/v1/properties/{property_id}/items",
        json={
            "item_code": "rent",
            "name": "档案-租金",
            "category": "费用",
            "nature": "费用信息",
            "value_type": "text",
            "value_text": "4500 元/月",
        },
        headers=_headers(),
        cookies=support.csrf_cookies(),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _set_job_failed(client: TestClient, job_id: str) -> None:
    with client.app.state.session_factory() as db:
        db.execute(
            text(
                "UPDATE agent_jobs SET status='failed', finished_at=now(), "
                "worker_id=NULL, lease_expires_at=NULL WHERE id=:id"
            ),
            {"id": job_id},
        )
        db.commit()


def _pause(role: str, reached: threading.Event, release: threading.Event, original):
    def wrapped(*args, **kwargs):
        if getattr(_LOCAL, "role", None) == role:
            reached.set()
            if not release.wait(10):
                raise RuntimeError("test synchronization timeout")
        return original(*args, **kwargs)

    return wrapped


def _run(role: str, operation):
    _LOCAL.role = role
    with support.db_session() as db:
        try:
            result = operation(db)
            db.commit()
            return ("ok", result)
        except AppError as exc:
            db.rollback()
            return ("error", exc.code)
        except Exception as exc:
            db.rollback()
            return ("exception", type(exc).__name__, str(exc))


def _active_and_jobs(material_id: str) -> tuple[list[dict], int]:
    with support.db_session() as db:
        rows = db.execute(
            text(
                "SELECT id,completed_at,closed_at FROM verification_tasks "
                "WHERE contract_material_id=:mid ORDER BY created_at,id"
            ),
            {"mid": material_id},
        ).mappings().all()
        jobs = db.execute(
            text(
                "SELECT count(*) FROM agent_jobs WHERE task_type='extract_contract_items' "
                "AND target_id IN (SELECT id FROM verification_tasks "
                "WHERE contract_material_id=:mid)"
            ),
            {"mid": material_id},
        ).scalar_one()
        return [dict(row) for row in rows], int(jobs)


def _assert_one_active(rows: list[dict]) -> None:
    active = [row for row in rows if row["completed_at"] is None and row["closed_at"] is None]
    closed = [row for row in rows if row["closed_at"] is not None]
    assert len(rows) == 2, rows
    assert len(active) == 1, rows
    assert len(closed) == 1, rows


def _setup(tmp_path: Path, *, link: bool = False) -> tuple:
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        property_id = _seed_property(client)
        material_id = _material(client, property_id)
        task = _task(client, property_id, material_id, f"m08-race-task-{uuid.uuid4()}")
        task_id = task["verification_id"]
        item_id = client.get(f"/api/v1/verifications/{task_id}").json()["items"][0]["id"]
        archive_id = _archive_item(client, property_id)
        if link:
            linked = client.post(
                f"/api/v1/verification-items/{item_id}/archive-link",
                json={"archive_item_id": archive_id},
                headers=_headers(),
                cookies=support.csrf_cookies(),
            )
            assert linked.status_code == 200, linked.text
        _set_job_failed(client, task["job_id"])
    return user, property_id, material_id, task_id, item_id, archive_id


def _other_first(monkeypatch, role: str, other_operation, recheck_operation):
    reached = threading.Event()
    release = threading.Event()
    original, attr, call = other_operation
    monkeypatch.setattr(service.repo, attr, _pause(role, reached, release, original))
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            other = pool.submit(_run, role, call)
            assert reached.wait(10), "other operation never reached its pause point"
            recheck_started = threading.Event()

            def recheck():
                recheck_started.set()
                return _run("recheck", recheck_operation)

            recheck_future = pool.submit(recheck)
            assert recheck_started.wait(10), "recheck did not start"
            release.set()
            return other.result(timeout=20), recheck_future.result(timeout=20)
    finally:
        release.set()


def _recheck_first(monkeypatch, other_operation, recheck_operation):
    reached = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(
        service.repo,
        "close_task",
        _pause("recheck", reached, release, service.repo.close_task),
    )
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            recheck_future = pool.submit(_run, "recheck", recheck_operation)
            assert reached.wait(10), "recheck never reached close_task"
            other_started = threading.Event()

            def other():
                other_started.set()
                return _run("other", other_operation)

            other_future = pool.submit(other)
            assert other_started.wait(10), "other operation did not start"
            release.set()
            return recheck_future.result(timeout=20), other_future.result(timeout=20)
    finally:
        release.set()


def _recheck_call(user, task_id: str, key: str):
    return lambda db: service.recheck_task(db, user, uuid.UUID(task_id), key)


def _dispose_call(user, item_id: str):
    return lambda db: service.dispose_item(db, user, uuid.UUID(item_id), "ignore", None, None)


def _link_call(user, item_id: str, archive_id: str):
    return lambda db: service.link_archive_item(
        db, user, uuid.UUID(item_id), uuid.UUID(archive_id)
    )


def _clear_call(user, item_id: str):
    return lambda db: service.clear_archive_item(db, user, uuid.UUID(item_id))


def test_other_write_first_then_recheck_dispose(tmp_path: Path, monkeypatch) -> None:
    user, _pid, material_id, task_id, item_id, _ = _setup(tmp_path)
    other_result, recheck_result = _other_first(
        monkeypatch,
        "other",
        (service.repo.update_disposition, "update_disposition", _dispose_call(user, item_id)),
        _recheck_call(user, task_id, f"m08-race-recheck-{uuid.uuid4()}"),
    )
    assert other_result[0] == "ok", other_result
    assert recheck_result[0] == "ok", recheck_result
    rows, jobs = _active_and_jobs(material_id)
    _assert_one_active(rows)
    assert jobs == 2
    with support.db_session() as db:
        assert db.execute(
            text("SELECT disposition FROM verification_items WHERE id=:id"),
            {"id": item_id},
        ).scalar_one() == "ignored"


def test_recheck_first_then_dispose_is_rejected(tmp_path: Path, monkeypatch) -> None:
    user, _pid, material_id, task_id, item_id, _ = _setup(tmp_path)
    recheck_result, other_result = _recheck_first(
        monkeypatch,
        _dispose_call(user, item_id),
        _recheck_call(user, task_id, f"m08-race-recheck-{uuid.uuid4()}"),
    )
    assert recheck_result[0] == "ok", recheck_result
    assert other_result == ("error", "STATE_ILLEGAL"), other_result
    rows, jobs = _active_and_jobs(material_id)
    _assert_one_active(rows)
    assert jobs == 2
    with support.db_session() as db:
        assert db.execute(
            text("SELECT disposition FROM verification_items WHERE id=:id"),
            {"id": item_id},
        ).scalar_one() == "pending"


def test_other_write_first_then_recheck_link(tmp_path: Path, monkeypatch) -> None:
    user, _pid, material_id, task_id, item_id, archive_id = _setup(tmp_path)
    assert archive_id is not None
    other_result, recheck_result = _other_first(
        monkeypatch,
        "other",
        (service.repo.set_archive_link, "set_archive_link", _link_call(user, item_id, archive_id)),
        _recheck_call(user, task_id, f"m08-race-recheck-{uuid.uuid4()}"),
    )
    assert other_result[0] == "ok", other_result
    assert recheck_result[0] == "ok", recheck_result
    rows, jobs = _active_and_jobs(material_id)
    _assert_one_active(rows)
    assert jobs == 2
    with support.db_session() as db:
        row = db.execute(
            text("SELECT archive_link_status, archive_item_id FROM verification_items WHERE id=:id"),
            {"id": item_id},
        ).one()
        assert row == ("linked", uuid.UUID(archive_id))


def test_recheck_first_then_link_is_rejected(tmp_path: Path, monkeypatch) -> None:
    user, _pid, material_id, task_id, item_id, archive_id = _setup(tmp_path)
    assert archive_id is not None
    recheck_result, other_result = _recheck_first(
        monkeypatch,
        _link_call(user, item_id, archive_id),
        _recheck_call(user, task_id, f"m08-race-recheck-{uuid.uuid4()}"),
    )
    assert recheck_result[0] == "ok", recheck_result
    assert other_result == ("error", "STATE_ILLEGAL"), other_result
    rows, jobs = _active_and_jobs(material_id)
    _assert_one_active(rows)
    assert jobs == 2
    with support.db_session() as db:
        assert db.execute(
            text("SELECT archive_link_status FROM verification_items WHERE id=:id"),
            {"id": item_id},
        ).scalar_one() == "unlinked"


def test_other_write_first_then_recheck_clear(tmp_path: Path, monkeypatch) -> None:
    user, _pid, material_id, task_id, item_id, archive_id = _setup(tmp_path, link=True)
    assert archive_id is not None
    other_result, recheck_result = _other_first(
        monkeypatch,
        "other",
        (service.repo.set_archive_link, "set_archive_link", _clear_call(user, item_id)),
        _recheck_call(user, task_id, f"m08-race-recheck-{uuid.uuid4()}"),
    )
    assert other_result[0] == "ok", other_result
    assert recheck_result[0] == "ok", recheck_result
    rows, jobs = _active_and_jobs(material_id)
    _assert_one_active(rows)
    assert jobs == 2
    with support.db_session() as db:
        row = db.execute(
            text("SELECT archive_link_status, archive_item_id FROM verification_items WHERE id=:id"),
            {"id": item_id},
        ).one()
        assert row == ("unlinked", None)


def test_recheck_first_then_clear_is_rejected(tmp_path: Path, monkeypatch) -> None:
    user, _pid, material_id, task_id, item_id, archive_id = _setup(tmp_path, link=True)
    assert archive_id is not None
    recheck_result, other_result = _recheck_first(
        monkeypatch,
        _clear_call(user, item_id),
        _recheck_call(user, task_id, f"m08-race-recheck-{uuid.uuid4()}"),
    )
    assert recheck_result[0] == "ok", recheck_result
    assert other_result == ("error", "STATE_ILLEGAL"), other_result
    rows, jobs = _active_and_jobs(material_id)
    _assert_one_active(rows)
    assert jobs == 2
    with support.db_session() as db:
        assert db.execute(
            text("SELECT archive_link_status FROM verification_items WHERE id=:id"),
            {"id": item_id},
        ).scalar_one() == "linked"


def test_create_first_paused_then_recheck_no_duplicate_or_orphan(tmp_path: Path, monkeypatch) -> None:
    user, property_id, material_id, task_id, _item_id, _ = _setup(tmp_path)
    reached = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(
        service.repo,
        "unfinished_task_for_material",
        _pause("create", reached, release, service.repo.unfinished_task_for_material),
    )
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            create_future = pool.submit(
                _run,
                "create",
                lambda db: service.create_task(
                    db,
                    user,
                    uuid.UUID(property_id),
                    uuid.UUID(material_id),
                    f"m08-race-create-{uuid.uuid4()}",
                ),
            )
            assert reached.wait(10), "create never reached the active-task check"
            recheck_future = pool.submit(
                _run,
                "recheck",
                _recheck_call(user, task_id, f"m08-race-recheck-{uuid.uuid4()}"),
            )
            recheck_result = recheck_future.result(timeout=20)
            release.set()
            create_result = create_future.result(timeout=20)
    finally:
        release.set()
    assert recheck_result[0] == "ok", recheck_result
    assert create_result == ("error", "STATE_ILLEGAL"), create_result
    rows, jobs = _active_and_jobs(material_id)
    _assert_one_active(rows)
    assert jobs == 2
    with support.db_session() as db:
        assert db.execute(
            text("SELECT count(*) FROM agent_jobs WHERE enqueue_key LIKE 'm08-race-create-%'")
        ).scalar_one() == 0


def test_recheck_first_then_create_is_rejected_without_job(tmp_path: Path, monkeypatch) -> None:
    user, property_id, material_id, task_id, _item_id, _ = _setup(tmp_path)
    reached = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(
        service.repo,
        "close_task",
        _pause("recheck", reached, release, service.repo.close_task),
    )
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            recheck_future = pool.submit(
                _run,
                "recheck",
                _recheck_call(user, task_id, f"m08-race-recheck-{uuid.uuid4()}"),
            )
            assert reached.wait(10), "recheck never reached close_task"
            create_key = f"m08-race-create-{uuid.uuid4()}"
            create_future = pool.submit(
                _run,
                "create",
                lambda db: service.create_task(
                    db, user, uuid.UUID(property_id), uuid.UUID(material_id), create_key
                ),
            )
            create_result = create_future.result(timeout=20)
            release.set()
            recheck_result = recheck_future.result(timeout=20)
    finally:
        release.set()
    assert recheck_result[0] == "ok", recheck_result
    assert create_result == ("error", "STATE_ILLEGAL"), create_result
    rows, jobs = _active_and_jobs(material_id)
    _assert_one_active(rows)
    assert jobs == 2
    with support.db_session() as db:
        assert db.execute(
            text("SELECT count(*) FROM agent_jobs WHERE enqueue_key=:key"),
            {"key": create_key},
        ).scalar_one() == 0
