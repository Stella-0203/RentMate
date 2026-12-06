"""M08 active recheck: closure, new snapshot, Job eligibility and guards."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.modules.verification import service
from app.shared.errors import AppError
from app.shared.errors import AppError
from tests import _m08_support as support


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
        json={"name": f"m08-recheck-{uuid.uuid4().hex[:8]}"},
        headers=_headers(),
        cookies=support.csrf_cookies(),
    )
    assert prop.status_code == 201, prop.text
    return prop.json()["id"]


def _material(client: TestClient, property_id: str, text_value: str = "合同：月租金 4500 元") -> str:
    response = client.post(
        f"/api/v1/properties/{property_id}/materials",
        json={"content_text": text_value},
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


def _set_job(client: TestClient, job_id: str, status: str) -> None:
    finished = "now()" if status in {"succeeded", "failed", "cancelled"} else "NULL"
    next_attempt = (
        "now() + interval '60 seconds'" if status == "queued" else "NULL"
    )
    worker = "NULL"
    lease = "NULL"
    attempt = "0"
    if status == "running":
        worker = "'worker-test'"
        lease = "now() + interval '5 minutes'"
        attempt = "1"
    with client.app.state.session_factory() as db:
        db.execute(
            text(
                "UPDATE agent_jobs SET status=:status, finished_at=" + finished
                + ", next_attempt_at=" + next_attempt
                + ", worker_id=" + worker
                + ", lease_expires_at=" + lease
                + ", attempt=" + attempt
                + " WHERE id=:id"
            ),
            {"status": status, "id": job_id},
        )
        db.commit()


def _recheck(client: TestClient, task_id: str, key: str):
    return client.post(
        f"/api/v1/verifications/{task_id}/recheck",
        headers=_headers(key),
        cookies=support.csrf_cookies(),
    )


def test_recheck_closes_old_and_creates_new_task_and_job(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        property_id = _seed_property(client)
        material_id = _material(client, property_id)
        old_key = f"m08-recheck-old-{uuid.uuid4()}"
        old = _task(client, property_id, material_id, old_key)
        old_task = old["verification_id"]
        old_job = old["job_id"]
        _set_job(client, old_job, "failed")

        key = f"m08-recheck-new-{uuid.uuid4()}"
        response = _recheck(client, old_task, key)
        assert response.status_code == 202, response.text
        new = response.json()
        assert set(new) == {"verification_id", "job_id", "replayed"}
        assert new["verification_id"] != old_task
        assert new["job_id"] != old_job
        assert new["replayed"] is False

        old_view = client.get(f"/api/v1/verifications/{old_task}").json()
        assert old_view["status"] == "closed"
        assert old_view["closed_reason"] == "user_recheck"
        assert old_view["supersedes_task_id"] is None
        assert len(old_view["items"]) == 10

        new_view = client.get(f"/api/v1/verifications/{new['verification_id']}").json()
        assert new_view["status"] == "processing"
        assert new_view["closed_reason"] is None
        assert new_view["supersedes_task_id"] == old_task
        assert len(new_view["items"]) == 10

        listing = client.get(f"/api/v1/properties/{property_id}/verifications")
        assert listing.status_code == 200
        assert [(row["id"], row["status"]) for row in listing.json()["items"]] == [
            (new["verification_id"], "processing"),
            (old_task, "closed"),
        ]

        # Closed tasks remain readable but are no longer writable.
        item_id = old_view["items"][0]["id"]
        disposed = client.post(
            f"/api/v1/verification-items/{item_id}/disposition",
            json={"action": "ignore"},
            headers=_headers(),
            cookies=support.csrf_cookies(),
        )
        assert disposed.status_code == 409
        linked = client.post(
            f"/api/v1/verification-items/{item_id}/archive-link",
            json={"archive_item_id": str(uuid.uuid4())},
            headers=_headers(),
            cookies=support.csrf_cookies(),
        )
        assert linked.status_code == 409
        cleared = client.delete(
            f"/api/v1/verification-items/{item_id}/archive-link",
            headers=_headers(),
            cookies=support.csrf_cookies(),
        )
        assert cleared.status_code == 409

        with support.db_session() as db:
            with pytest.raises(AppError) as closed_complete:
                service.complete_task(db, user, uuid.UUID(old_task))
            assert closed_complete.value.code == "STATE_ILLEGAL"

        # Same recheck Key replays the new task; the old create Key cannot be
        # reused as a recheck request.
        replay = _recheck(client, old_task, key)
        assert replay.status_code == 200, replay.text
        assert replay.json() == {
            "verification_id": new["verification_id"],
            "job_id": new["job_id"],
            "replayed": True,
        }
        wrong_key = _recheck(client, old_task, old_key)
        assert wrong_key.status_code == 422
        assert wrong_key.json()["code"] == "VALIDATION_FAILED"

        # W3-B: a create request must not reuse a recheck Key and receive the
        # recheck successor as its "created" task.
        reverse = client.post(
            f"/api/v1/properties/{property_id}/verifications",
            json={"material_id": material_id},
            headers=_headers(key),
            cookies=support.csrf_cookies(),
        )
        assert reverse.status_code == 422
        assert reverse.json()["code"] == "VALIDATION_FAILED"
        assert reverse.json()["details"] == [
            {"field": "Idempotency-Key", "issue": "mismatch"}
        ]

        # The active new task has a queued Job, so it is not eligible.
        not_ready = _recheck(client, new["verification_id"], f"m08-recheck-queued-{uuid.uuid4()}")
        assert not_ready.status_code == 409
        assert client.get(f"/api/v1/verifications/{new['verification_id']}").json()["status"] == "processing"

        # JOB-01/02 expose the terminal old Job and the real new Job.
        old_job_body = client.get(f"/api/v1/jobs/{old_job}")
        assert old_job_body.status_code == 200, old_job_body.text
        assert old_job_body.json()["status"] == "failed"
        jobs = client.get(
            "/api/v1/jobs",
            params={"target_type": "verification_task", "target_id": old_task},
        )
        assert jobs.status_code == 200, jobs.text
        assert [row["id"] for row in jobs.json()["items"]] == [old_job]


def test_job_status_eligibility_and_completed_task_guard(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        property_id = _seed_property(client)
        material_id = _material(client, property_id)

        for status in ("queued", "running", "succeeded"):
            status_material = _material(client, property_id, f"合同：{status}")
            old = _task(client, property_id, status_material, f"m08-elig-{status}-{uuid.uuid4()}")
            _set_job(client, old["job_id"], status)
            response = _recheck(
                client, old["verification_id"], f"m08-recheck-{status}-{uuid.uuid4()}"
            )
            assert response.status_code == 409, (status, response.text)
            assert response.json()["code"] == "STATE_ILLEGAL"
            assert client.get(f"/api/v1/verifications/{old['verification_id']}").json()["status"] == "processing"

        for status in ("failed", "cancelled"):
            status_material = _material(client, property_id, f"合同：{status}")
            old = _task(client, property_id, status_material, f"m08-elig-ok-{status}-{uuid.uuid4()}")
            _set_job(client, old["job_id"], status)
            response = _recheck(
                client, old["verification_id"], f"m08-recheck-ok-{status}-{uuid.uuid4()}"
            )
            assert response.status_code == 202, (status, response.text)
            assert client.get(f"/api/v1/verifications/{old['verification_id']}").json()["status"] == "closed"

        completed_material = _material(client, property_id, "合同：completed")
        completed = _task(client, property_id, completed_material, f"m08-completed-{uuid.uuid4()}")
        _set_job(client, completed["job_id"], "failed")
        with support.db_session() as db:
            db.execute(
                text("UPDATE verification_tasks SET completed_at=now() WHERE id=:id"),
                {"id": completed["verification_id"]},
            )
            db.commit()
        response = _recheck(
            client, completed["verification_id"], f"m08-recheck-completed-{uuid.uuid4()}"
        )
        assert response.status_code == 409
        assert response.json()["code"] == "STATE_ILLEGAL"


def test_recheck_rejects_foreign_task_and_missing_key(tmp_path: Path):
    owner = support.new_user()
    stranger = support.new_user()
    support.provision_user(owner)
    support.provision_user(stranger)
    with support.api_client(tmp_path, owner) as client:
        property_id = _seed_property(client)
        material_id = _material(client, property_id)
        old = _task(client, property_id, material_id, f"m08-foreign-{uuid.uuid4()}")
        _set_job(client, old["job_id"], "failed")
        task_id = old["verification_id"]

    with support.api_client(tmp_path, stranger) as other:
        response = _recheck(other, task_id, f"m08-foreign-key-{uuid.uuid4()}")
        assert response.status_code == 404
        assert response.json()["code"] == "OVERREACH"

    with support.api_client(tmp_path, owner) as client:
        missing = client.post(
            f"/api/v1/verifications/{task_id}/recheck",
            headers=_headers(),
            cookies=support.csrf_cookies(),
        )
        assert missing.status_code == 422
        assert missing.json()["code"] == "VALIDATION_FAILED"

def test_contract_job_unique_per_task_and_job_query_validation(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        property_id = _seed_property(client)
        material_id = _material(client, property_id)
        created = _task(client, property_id, material_id, f"m08-unique-{uuid.uuid4()}")
        task_id = created["verification_id"]

        with support.db_session() as db:
            with pytest.raises(IntegrityError):
                db.execute(
                    text(
                        "INSERT INTO agent_jobs "
                        "(user_id,task_type,target_type,target_id,status,payload,enqueue_key) "
                        "VALUES (:uid,'extract_contract_items','verification_task',:tid,"
                        "'queued','{}'::jsonb,:key)"
                    ),
                    {
                        "uid": user.id,
                        "tid": task_id,
                        "key": f"m08-extra-{uuid.uuid4()}",
                    },
                )
                db.flush()
            db.rollback()

        bad = client.get(
            "/api/v1/jobs",
            params={"target_type": "not-a-target", "target_id": task_id},
        )
        assert bad.status_code == 422
        assert bad.json()["code"] == "VALIDATION_FAILED"

        missing = client.get(f"/api/v1/jobs/{uuid.uuid4()}")
        assert missing.status_code == 404
        assert missing.json()["code"] == "OVERREACH"

def test_two_concurrent_rechecks_create_only_one_successor(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        property_id = _seed_property(client)
        material_id = _material(client, property_id)
        old = _task(client, property_id, material_id, f"m08-race-old-{uuid.uuid4()}")
        _set_job(client, old["job_id"], "failed")
        old_task = old["verification_id"]

    def attempt(key: str):
        with support.db_session() as db:
            try:
                result = service.recheck_task(db, user, uuid.UUID(old_task), key)
                db.commit()
                return ("ok", str(result.task_id), str(result.job_id), result.replayed)
            except AppError as exc:
                db.rollback()
                return ("error", exc.code, None, None)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                attempt,
                [f"m08-race-a-{uuid.uuid4()}", f"m08-race-b-{uuid.uuid4()}"],
            )
        )
    outcomes = [row[0] for row in results]
    assert outcomes.count("ok") == 1, results
    assert outcomes.count("error") == 1, results
    with support.db_session() as db:
        tasks = db.execute(
            text(
                "SELECT id, completed_at, closed_at FROM verification_tasks "
                "WHERE contract_material_id=:mid ORDER BY created_at, id"
            ),
            {"mid": material_id},
        ).mappings().all()
        assert len(tasks) == 2
        assert sum(row["closed_at"] is not None for row in tasks) == 1
        assert sum(row["completed_at"] is None and row["closed_at"] is None for row in tasks) == 1
        assert sum(
            db.execute(
                text(
                    "SELECT count(*) FROM agent_jobs WHERE target_type='verification_task' "
                    "AND target_id IN (SELECT id FROM verification_tasks "
                    "WHERE contract_material_id=:mid)"
                ),
                {"mid": material_id},
            ).scalar_one()
            for _ in (0,)
        ) == 2

def test_two_concurrent_rechecks_with_same_key_replay_one_successor(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        property_id = _seed_property(client)
        material_id = _material(client, property_id, "合同：same-key")
        old = _task(client, property_id, material_id, f"m08-same-old-{uuid.uuid4()}")
        _set_job(client, old["job_id"], "cancelled")
        old_task = old["verification_id"]
    key = f"m08-same-{uuid.uuid4()}"

    def attempt(_index: int):
        with support.db_session() as db:
            try:
                result = service.recheck_task(db, user, uuid.UUID(old_task), key)
                db.commit()
                return (str(result.task_id), str(result.job_id), result.replayed)
            except AppError as exc:
                db.rollback()
                return ("error", exc.code, None)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, [0, 1]))
    assert all(row[0] != "error" for row in results), results
    assert {row[0] for row in results} != {"error"}
    assert results[0][0] == results[1][0]
    assert results[0][1] == results[1][1]
    assert sorted(row[2] for row in results) == [False, True]
