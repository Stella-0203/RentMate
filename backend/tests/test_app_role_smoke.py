"""W1-B app-role smoke across M01–M12.

Fixtures and cleanup use the administrator URL; the application under test is
built with DATABASE_URL_APP, so every request exercises rentmate_app grants.
"""

import os
import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.core.settings import Settings
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from app.modules.agent.cleanup import make_cleanup_handler
from app.modules.agent.jobs import register_handler
from app.worker_main import run_iteration
from app.ports.storage import LocalStorage

_ORIGIN = "http://testserver"
_PREFIX = "w1-app-"
_PASSWORD = "w1-app-password"


def _settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        database_url=os.environ["DATABASE_URL_APP"],
        database_url_migrator=os.environ["DATABASE_URL_MIGRATOR"],
        storage_dir=str(tmp_path / "uploads"),
        llm_enabled=False,
        allow_register=True,
        cookie_secure=False,
        session_absolute_ttl_seconds=None,
        session_idle_ttl_seconds=None,
        allowed_origins=_ORIGIN,
    )


def _headers(client: TestClient, *, csrf: bool = False) -> dict[str, str]:
    headers = {"Origin": _ORIGIN}
    if csrf:
        token = client.cookies.get("csrf_token")
        assert token
        headers["X-CSRF-Token"] = token
    return headers


def _admin_engine():
    return create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)


def _purge() -> None:
    engine = _admin_engine()
    try:
        with engine.begin() as db:
            db.execute(text("SET LOCAL rentmate.history_maintenance = 'on'"))
            user_ids = db.execute(
                text("SELECT id FROM users WHERE email LIKE :p"), {"p": f"{_PREFIX}%"}
            ).scalars().all()
            if not user_ids:
                return
            plan_ids = db.execute(
                text("SELECT id FROM rental_plans WHERE user_id = ANY(:u)"), {"u": user_ids}
            ).scalars().all()
            property_ids = db.execute(
                text("SELECT id FROM properties WHERE plan_id = ANY(:p)"), {"p": plan_ids}
            ).scalars().all() if plan_ids else []
            # child tables first, respecting RESTRICT/deferred FKs
            if property_ids:
                db.execute(
                    text("DELETE FROM issue_links WHERE issue_id IN (SELECT id FROM issues WHERE property_id = ANY(:p))"),
                    {"p": property_ids},
                )
                db.execute(
                    text("DELETE FROM issue_logs WHERE issue_id IN (SELECT id FROM issues WHERE property_id = ANY(:p))"),
                    {"p": property_ids},
                )
                db.execute(text("DELETE FROM issues WHERE property_id = ANY(:p)"), {"p": property_ids})
                db.execute(
                    text("DELETE FROM verification_items WHERE task_id IN (SELECT id FROM verification_tasks WHERE property_id = ANY(:p))"),
                    {"p": property_ids},
                )
                db.execute(
                    text("DELETE FROM verification_tasks WHERE property_id = ANY(:p)"), {"p": property_ids}
                )
                db.execute(
                    text("DELETE FROM comparison_summaries WHERE result_id IN (SELECT id FROM comparison_results WHERE comparison_plan_id IN (SELECT id FROM comparison_plans WHERE plan_id = ANY(:p)))"),
                    {"p": plan_ids},
                )
                db.execute(
                    text("DELETE FROM comparison_results WHERE comparison_plan_id IN (SELECT id FROM comparison_plans WHERE plan_id = ANY(:p))"),
                    {"p": plan_ids},
                )
                db.execute(
                    text("DELETE FROM comparison_plan_properties WHERE comparison_plan_id IN (SELECT id FROM comparison_plans WHERE plan_id = ANY(:p))"),
                    {"p": plan_ids},
                )
                db.execute(
                    text("DELETE FROM comparison_dimensions WHERE comparison_plan_id IN (SELECT id FROM comparison_plans WHERE plan_id = ANY(:p))"),
                    {"p": plan_ids},
                )
                db.execute(
                    text("DELETE FROM comparison_plans WHERE plan_id = ANY(:p)"), {"p": plan_ids}
                )
                db.execute(
                    text("DELETE FROM extracted_claims WHERE property_id = ANY(:p)"),
                    {"p": property_ids},
                )
                db.execute(
                    text("DELETE FROM communication_versions WHERE record_id IN (SELECT id FROM communication_records WHERE property_id = ANY(:p))"),
                    {"p": property_ids},
                )
                db.execute(
                    text("DELETE FROM communication_records WHERE property_id = ANY(:p)"),
                    {"p": property_ids},
                )
                db.execute(
                    text("DELETE FROM viewing_observations WHERE viewing_record_id IN (SELECT id FROM viewing_records WHERE property_id = ANY(:p))"),
                    {"p": property_ids},
                )
                db.execute(
                    text("DELETE FROM viewing_records WHERE property_id = ANY(:p)"), {"p": property_ids}
                )
                db.execute(
                    text("DELETE FROM difference_record_assertions WHERE difference_id IN (SELECT id FROM difference_records WHERE item_id IN (SELECT id FROM information_items WHERE property_id = ANY(:p)))"),
                    {"p": property_ids},
                )
                db.execute(
                    text("DELETE FROM difference_records WHERE item_id IN (SELECT id FROM information_items WHERE property_id = ANY(:p))"),
                    {"p": property_ids},
                )
                db.execute(
                    text(
                        "UPDATE information_items SET confirm_status='pending', "
                        "baseline_assertion_id=NULL, baseline_value_text=NULL, "
                        "baseline_value_num=NULL, baseline_value_bool=NULL, "
                        "status_before_exclusion=NULL "
                        "WHERE property_id = ANY(:p)"
                    ),
                    {"p": property_ids},
                )
                db.execute(
                    text("DELETE FROM information_history WHERE item_id IN (SELECT id FROM information_items WHERE property_id = ANY(:p))"),
                    {"p": property_ids},
                )
                db.execute(
                    text("DELETE FROM source_assertions WHERE item_id IN (SELECT id FROM information_items WHERE property_id = ANY(:p))"),
                    {"p": property_ids},
                )
                db.execute(
                    text("DELETE FROM information_items WHERE property_id = ANY(:p)"), {"p": property_ids}
                )
                db.execute(
                    text("DELETE FROM material_links WHERE material_id IN (SELECT id FROM materials WHERE plan_id = ANY(:p))"),
                    {"p": plan_ids},
                )
                db.execute(text("DELETE FROM materials WHERE plan_id = ANY(:p)"), {"p": plan_ids})
                db.execute(text("DELETE FROM properties WHERE plan_id = ANY(:p)"), {"p": plan_ids})
            if plan_ids:
                db.execute(text("DELETE FROM requirements WHERE plan_id = ANY(:p)"), {"p": plan_ids})
                db.execute(text("DELETE FROM rental_plans WHERE id = ANY(:p)"), {"p": plan_ids})
            db.execute(text("DELETE FROM agent_jobs WHERE user_id = ANY(:u)"), {"u": user_ids})
            db.execute(text("DELETE FROM user_sessions WHERE user_id = ANY(:u)"), {"u": user_ids})
            db.execute(text("DELETE FROM users WHERE id = ANY(:u)"), {"u": user_ids})
    finally:
        engine.dispose()


@pytest.fixture(autouse=True)
def _cleanup():
    _purge()
    yield
    _purge()


def test_app_role_m01_m12_smoke(tmp_path):
    app = create_app(_settings(tmp_path))
    with TestClient(app, headers={"Origin": _ORIGIN}) as client:
        email = f"{_PREFIX}{uuid.uuid4().hex[:10]}@example.com"
        registered = client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": _PASSWORD, "display_name": "App Smoke"},
        )
        assert registered.status_code == 200, registered.text
        user_id = registered.json()["id"]

        plan = client.post(
            "/api/v1/plans",
            headers=_headers(client, csrf=True),
            json={"name": "W1 app plan"},
        )
        assert plan.status_code == 201, plan.text
        plan_id = plan.json()["id"]

        requirement = client.post(
            f"/api/v1/plans/{plan_id}/requirements",
            headers=_headers(client, csrf=True),
            json={"name": "预算", "kind": "preference", "dimension": "budget"},
        )
        assert requirement.status_code == 201, requirement.text

        properties = []
        for name in ("A", "B"):
            response = client.post(
                f"/api/v1/plans/{plan_id}/properties",
                headers=_headers(client, csrf=True),
                json={"name": name},
            )
            assert response.status_code == 201, response.text
            properties.append(response.json()["id"])
        property_id = properties[0]

        material = client.post(
            f"/api/v1/properties/{property_id}/materials",
            headers=_headers(client, csrf=True),
            json={"content_text": "租金 4500 元/月，押一付三。"},
        )
        assert material.status_code == 202, material.text
        material_id = material.json()["material"]["id"]
        job_id = material.json()["job"]["id"]
        assert client.get(f"/api/v1/jobs/{job_id}").status_code == 200
        assert client.get(f"/api/v1/materials/{material_id}/claims").json() == {"items": []}

        communication = client.post(
            f"/api/v1/properties/{property_id}/communications",
            headers=_headers(client, csrf=True),
            json={
                "occurred_at": datetime.now(timezone.utc).isoformat(),
                "content": "房东承诺可养宠物。",
            },
        )
        assert communication.status_code == 201, communication.text
        cid = communication.json()["id"]
        appended = client.post(
            f"/api/v1/communications/{cid}/versions",
            headers=_headers(client, csrf=True),
            json={"content": "补充：可短租。"},
        )
        assert appended.status_code == 201, appended.text
        version_id = appended.json()["id"]

        viewing = client.post(
            f"/api/v1/properties/{property_id}/viewings",
            headers=_headers(client, csrf=True),
            json={"viewed_at": datetime.now(timezone.utc).isoformat(), "remark": "下午看房"},
        )
        assert viewing.status_code == 201, viewing.text
        vid = viewing.json()["id"]
        observation = client.post(
            f"/api/v1/viewings/{vid}/observations",
            headers=_headers(client, csrf=True),
            json={"content": "采光好"},
        )
        assert observation.status_code == 201, observation.text
        organized = client.post(
            f"/api/v1/viewings/{vid}/organize",
            headers={**_headers(client, csrf=True), "Idempotency-Key": "w1-smoke-viewing"},
        )
        assert organized.status_code == 202, organized.text

        item = client.post(
            f"/api/v1/properties/{property_id}/items",
            headers=_headers(client, csrf=True),
            json={
                "name": "租金",
                "category": "费用",
                "nature": "费用信息",
                "value_type": "number",
                "value_number": "4500",
                "value_unit": "元/月",
            },
        )
        assert item.status_code == 201, item.text
        item_id = item.json()["id"]
        confirmed = client.post(
            f"/api/v1/items/{item_id}/confirm",
            headers=_headers(client, csrf=True),
            json={"version": item.json()["version"]},
        )
        assert confirmed.status_code == 200, confirmed.text

        issue = client.post(
            f"/api/v1/properties/{property_id}/issues",
            headers=_headers(client, csrf=True),
            json={"title": "需要确认"},
        )
        assert issue.status_code == 201, issue.text
        iid = issue.json()["id"]
        assert client.post(
            f"/api/v1/issues/{iid}/logs",
            headers=_headers(client, csrf=True),
            json={"content": "已记录"},
        ).status_code == 201
        assert client.post(
            f"/api/v1/issues/{iid}/links",
            headers=_headers(client, csrf=True),
            json={"target_type": "material", "target_id": material_id},
        ).status_code == 201

        verification = client.post(
            f"/api/v1/properties/{property_id}/verifications",
            headers={**_headers(client, csrf=True), "Idempotency-Key": "w1-smoke-verification"},
            json={"material_id": material_id},
        )
        assert verification.status_code == 202, verification.text
        verification_id = verification.json()["verification_id"]
        task = client.get(f"/api/v1/verifications/{verification_id}")
        assert task.status_code == 200, task.text
        items = task.json()["items"]
        assert len(items) == 10
        linked = client.post(
            f"/api/v1/verification-items/{items[0]['id']}/archive-link",
            headers=_headers(client, csrf=True),
            json={"archive_item_id": item_id},
        )
        assert linked.status_code == 200, linked.text
        disposed = client.post(
            f"/api/v1/verification-items/{items[1]['id']}/disposition",
            headers=_headers(client, csrf=True),
            json={"action": "accept"},
        )
        assert disposed.status_code == 200, disposed.text

        comparison = client.post(
            f"/api/v1/plans/{plan_id}/comparisons",
            headers=_headers(client, csrf=True),
            json={"name": "W1 compare", "property_ids": properties},
        )
        assert comparison.status_code == 201, comparison.text
        comparison_id = comparison.json()["id"]
        generated = client.post(
            f"/api/v1/comparisons/{comparison_id}/generate",
            headers={**_headers(client, csrf=True), "Idempotency-Key": "w1-smoke-comparison"},
        )
        assert generated.status_code == 200, generated.text
        assert client.get(f"/api/v1/comparisons/{comparison_id}/results").status_code == 200

        # M07: seed a succeeded job + pending claim as admin, then let the app
        # role read and dispose it.  This exercises extracted_claims UPDATE.
        claim_id = _seed_claim(property_id, version_id)
        claims = client.get(f"/api/v1/communications/{cid}/claims")
        assert claims.status_code == 200, claims.text
        assert any(row["id"] == claim_id for row in claims.json()["items"])
        disposed_claim = client.post(
            f"/api/v1/claims/{claim_id}/dispose",
            headers=_headers(client, csrf=True),
            json={"action": "keep"},
        )
        assert disposed_claim.status_code == 200, disposed_claim.text

        # M12: promote through the admin connection, then read as app role.
        _promote(user_id)
        assert client.get("/api/v1/admin/overview").status_code == 200
        assert client.get("/api/v1/admin/jobs").status_code == 200

        # M11: delete creates a cleanup job; app role claims/completes it.
        deleted = client.delete(
            f"/api/v1/materials/{material_id}", headers=_headers(client, csrf=True)
        )
        assert deleted.status_code == 204, deleted.text
        _run_cleanup(_settings(tmp_path))

    # the app-role transaction really wrote rows
    engine = _admin_engine()
    try:
        with engine.connect() as db:
            assert db.execute(
                text("SELECT count(*) FROM rental_plans WHERE id=:id"), {"id": plan_id}
            ).scalar_one() == 1
    finally:
        engine.dispose()


def _promote(user_id: str) -> None:
    engine = _admin_engine()
    try:
        with engine.begin() as db:
            db.execute(
                text("UPDATE users SET role='admin', updated_at=now() WHERE id=:id"),
                {"id": user_id},
            )
    finally:
        engine.dispose()


def _seed_claim(property_id: str, version_id: str) -> str:
    import hashlib

    job_id = str(uuid.uuid4())
    claim_id = str(uuid.uuid4())
    digest = hashlib.sha256(f"w1-smoke-{claim_id}".encode()).hexdigest()
    engine = _admin_engine()
    try:
        with engine.begin() as db:
            db.execute(
                text(
                    """
                    INSERT INTO agent_jobs
                      (id, user_id, task_type, target_type, target_id, status,
                       attempt, max_attempts, payload, enqueue_key, started_at, finished_at)
                    VALUES
                      (:id, (SELECT user_id FROM properties p JOIN rental_plans r
                             ON r.id=p.plan_id WHERE p.id=:pid),
                       'extract_commitments', 'communication_version', :vid, 'succeeded',
                       0, 3, '{}'::jsonb, :key, now(), now())
                    """
                ),
                {"id": job_id, "pid": property_id, "vid": version_id, "key": f"w1-{job_id}"},
            )
            db.execute(
                text(
                    """
                    INSERT INTO extracted_claims
                      (id, property_id, source_type, communication_version_id,
                       claim_type, content, excerpt, disposition, agent_job_id,
                       content_hash)
                    VALUES
                      (:id, :pid, 'communication', :vid, 'commitment',
                       '可养宠物', '可养宠物', 'pending', :jid, :hash)
                    """
                ),
                {
                    "id": claim_id,
                    "pid": property_id,
                    "vid": version_id,
                    "jid": job_id,
                    "hash": digest,
                },
            )
    finally:
        engine.dispose()
    return claim_id


def _run_cleanup(settings: Settings) -> None:
    storage = LocalStorage(settings.storage_path)
    register_handler("cleanup_material_file", make_cleanup_handler(storage))
    engine = create_db_engine(settings.database_url)
    factory = create_session_factory(engine)
    try:
        run_iteration(
            factory,
            "w1-smoke-worker",
            datetime.now(timezone.utc),
            ("cleanup_material_file",),
        )
    finally:
        engine.dispose()
