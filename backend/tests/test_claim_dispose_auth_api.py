"""Real Cookie/CSRF API tests for M07-C dispose."""

import hashlib
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.core.settings import Settings
from app.main import create_app
from app.modules.archive.item_schemas import ItemCreate
from app.modules.archive.items_service import confirm_item, create_manual_item
from app.modules.extraction.models import ExtractedClaim
from app.modules.identity.schemas import CurrentUser

_PASSWORD = "m07-auth-password"
_PREFIX = "m07auth-"


@contextmanager
def _api(tmp_path: Path) -> Iterator[TestClient]:
    app = create_app(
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
    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        client.app = app
        try:
            yield client
        finally:
            _purge()


def _purge() -> None:
    engine = create_engine(os.environ["DATABASE_URL"])
    try:
        with engine.begin() as db:
            db.execute(text("SET LOCAL rentmate.history_maintenance = 'on'"))
            users = db.execute(
                text("SELECT id FROM users WHERE email LIKE :p"), {"p": f"{_PREFIX}%"}
            ).scalars().all()
            for uid in users:
                props = db.execute(
                    text(
                        "SELECT id FROM properties WHERE plan_id IN "
                        "(SELECT id FROM rental_plans WHERE user_id=:uid)"
                    ),
                    {"uid": uid},
                ).scalars().all()
                for pid in props:
                    db.execute(
                        text("UPDATE information_items SET baseline_assertion_id=NULL, confirm_status='pending' WHERE property_id=:pid"),
                        {"pid": pid},
                    )
                    db.execute(text("DELETE FROM extracted_claims WHERE property_id=:pid"), {"pid": pid})
                    item_filter = "item_id IN (SELECT id FROM information_items WHERE property_id=:pid)"
                    db.execute(text(f"UPDATE source_assertions SET revision_of=NULL, superseded_by=NULL WHERE {item_filter}"), {"pid": pid})
                    db.execute(text(f"DELETE FROM difference_record_assertions WHERE {item_filter}"), {"pid": pid})
                    db.execute(text(f"DELETE FROM information_history WHERE {item_filter}"), {"pid": pid})
                    db.execute(text(f"DELETE FROM difference_records WHERE {item_filter}"), {"pid": pid})
                    db.execute(text(f"DELETE FROM source_assertions WHERE {item_filter}"), {"pid": pid})
                    db.execute(text("DELETE FROM issue_links WHERE issue_id IN (SELECT id FROM issues WHERE property_id=:pid)"), {"pid": pid})
                    db.execute(text("DELETE FROM issue_logs WHERE issue_id IN (SELECT id FROM issues WHERE property_id=:pid)"), {"pid": pid})
                    db.execute(text("DELETE FROM issues WHERE property_id=:pid"), {"pid": pid})
                    db.execute(text("DELETE FROM viewing_observations WHERE viewing_record_id IN (SELECT id FROM viewing_records WHERE property_id=:pid)"), {"pid": pid})
                    db.execute(text("DELETE FROM viewing_records WHERE property_id=:pid"), {"pid": pid})
                    db.execute(text("DELETE FROM communication_versions WHERE record_id IN (SELECT id FROM communication_records WHERE property_id=:pid)"), {"pid": pid})
                    db.execute(text("DELETE FROM communication_records WHERE property_id=:pid"), {"pid": pid})
                    db.execute(text("DELETE FROM information_items WHERE property_id=:pid"), {"pid": pid})
                    db.execute(text("DELETE FROM properties WHERE id=:pid"), {"pid": pid})
                db.execute(text("DELETE FROM agent_jobs WHERE user_id=:uid"), {"uid": uid})
                db.execute(text("DELETE FROM rental_plans WHERE user_id=:uid"), {"uid": uid})
                db.execute(text("DELETE FROM users WHERE id=:uid"), {"uid": uid})
    finally:
        engine.dispose()


def _register(client: TestClient) -> tuple[uuid.UUID, str]:
    email = f"{_PREFIX}{uuid.uuid4()}@example.com"
    response = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": _PASSWORD, "display_name": "M07 Auth"},
    )
    assert response.status_code == 200, response.text
    return uuid.UUID(response.json()["id"]), email


def _csrf(client: TestClient) -> dict[str, str]:
    token = client.cookies.get("csrf_token")
    assert token
    return {"x-csrf-token": token}


def _login(client: TestClient, email: str) -> None:
    response = client.post(
        "/api/v1/auth/login", json={"email": email, "password": _PASSWORD}
    )
    assert response.status_code == 200, response.text


def _seed(client: TestClient, user_id: uuid.UUID, email: str) -> dict[str, uuid.UUID]:
    ids = {name: uuid.uuid4() for name in ("plan", "property", "communication", "version", "job", "claim", "item")}
    with client.app.state.session_factory() as db:
        db.execute(
            text("INSERT INTO rental_plans (id,user_id,name) VALUES (:id,:uid,:name)"),
            {"id": ids["plan"], "uid": user_id, "name": f"{_PREFIX}plan"},
        )
        db.execute(
            text("INSERT INTO properties (id,plan_id,name) VALUES (:id,:pid,:name)"),
            {"id": ids["property"], "pid": ids["plan"], "name": f"{_PREFIX}property"},
        )
        db.execute(
            text(
                "INSERT INTO communication_records (id,property_id,occurred_at,current_version_no) "
                "VALUES (:id,:pid,now(),1)"
            ),
            {"id": ids["communication"], "pid": ids["property"]},
        )
        db.execute(
            text(
                "INSERT INTO communication_versions (id,record_id,version_no,content,change_type,created_by) "
                "VALUES (:id,:rid,1,'沟通原文','create',:uid)"
            ),
            {"id": ids["version"], "rid": ids["communication"], "uid": user_id},
        )
        db.execute(
            text(
                "INSERT INTO agent_jobs "
                "(id,user_id,plan_id,task_type,target_type,target_id,status,payload,enqueue_key,finished_at) "
                "VALUES (:id,:uid,:plan,'extract_commitments','communication_version',:target,'succeeded','{}'::jsonb,:key,now())"
            ),
            {"id": ids["job"], "uid": user_id, "plan": ids["plan"], "target": ids["version"], "key": f"{_PREFIX}{uuid.uuid4()}"},
        )
        user = CurrentUser(
            id=user_id,
            email=email,
            display_name="M07 Auth",
            role="user",
            created_at=datetime.now(timezone.utc),
        )
        item = create_manual_item(
            db,
            user,
            ids["property"],
            ItemCreate(name="月租金", category="cost", nature="fact", value_type="text", value_text="旧值"),
        )
        confirm_item(db, user, item.id, item.version, None)
        claim = ExtractedClaim(
            property_id=ids["property"],
            source_type="communication",
            communication_version_id=ids["version"],
            claim_type="commitment",
            content="新值",
            excerpt="原文摘录",
            disposition="pending",
            agent_job_id=ids["job"],
            content_hash=hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
        )
        db.add(claim)
        db.commit()
        ids["claim"] = claim.id
        ids["item"] = item.id
    return ids


def _body(item_id: uuid.UUID, **extra: object) -> dict[str, object]:
    body = {
        "action": "archive",
        "target_item_id": str(item_id),
        "value": {"value_text": "新值"},
    }
    body.update(extra)
    return body


def test_real_cookie_auth_csrf_and_archive_confirmation(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, email = _register(client)
        ids = _seed(client, user_id, email)
        client.post("/api/v1/auth/logout", headers=_csrf(client))
        client.cookies.clear()

        unauth = client.post(f"/api/v1/claims/{ids['claim']}/dispose", json=_body(ids["item"]))
        assert unauth.status_code == 401
        assert unauth.json()["code"] == "AUTH_REQUIRED"

        _login(client, email)
        missing_csrf = client.post(f"/api/v1/claims/{ids['claim']}/dispose", json=_body(ids["item"]))
        assert missing_csrf.status_code == 403
        assert missing_csrf.json()["code"] == "CSRF_INVALID"

        first = client.post(
            f"/api/v1/claims/{ids['claim']}/dispose",
            json=_body(ids["item"]),
            headers=_csrf(client),
        )
        assert first.status_code == 409, first.text
        details = first.json()["details"]
        assert details["reason"] == "confirm_replace_required"
        assert set(details["current_value"]) == {"value_text", "value_number", "value_bool", "value_unit"}
        with client.app.state.session_factory() as db:
            assert db.execute(
                text("SELECT disposition FROM extracted_claims WHERE id=:id"),
                {"id": ids["claim"]},
            ).scalar_one() == "pending"
            assert db.execute(
                text("SELECT count(*) FROM source_assertions WHERE origin_claim_id=:id"),
                {"id": ids["claim"]},
            ).scalar_one() == 0

        stale = client.post(
            f"/api/v1/claims/{ids['claim']}/dispose",
            json=_body(
                ids["item"],
                confirm_replace=True,
                expected_item_version=details["item_version"] + 1,
            ),
            headers=_csrf(client),
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == "VERSION_CONFLICT"
        assert stale.json()["details"]["expected_version"] == details["item_version"] + 1

        confirmed = client.post(
            f"/api/v1/claims/{ids['claim']}/dispose",
            json=_body(
                ids["item"],
                confirm_replace=True,
                expected_item_version=details["item_version"],
            ),
            headers=_csrf(client),
        )
        assert confirmed.status_code == 200, confirmed.text
        body = confirmed.json()
        assert body["disposition"] == "archived"
        assert set(body) == {
            "id", "property_id", "claim_type", "content", "excerpt",
            "content_modified", "disposition", "source_kind", "source_id",
            "resulting_item_id", "resulting_issue_id", "available_for_verification",
            "target_item_code", "target_item_name", "condition_label",
            "agent_job_id", "created_at", "current_round",
        }


def test_real_cookie_cross_user_and_history_are_rejected(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_a, email_a = _register(client)
        ids_a = _seed(client, user_a, email_a)
        csrf_a = _csrf(client)
        client.post("/api/v1/auth/logout", headers=csrf_a)
        client.cookies.clear()

        user_b, email_b = _register(client)
        ids_b = _seed(client, user_b, email_b)
        client.post("/api/v1/auth/logout", headers=_csrf(client))
        client.cookies.clear()
        _login(client, email_a)

        other = client.post(
            f"/api/v1/claims/{ids_b['claim']}/dispose",
            json=_body(ids_b["item"]),
            headers=_csrf(client),
        )
        assert other.status_code == 404
        assert other.json()["code"] == "OVERREACH"

        with client.app.state.session_factory() as db:
            new_version = uuid.uuid4()
            db.execute(
                text(
                    "INSERT INTO communication_versions (id,record_id,version_no,content,change_type,created_by) "
                    "VALUES (:id,:rid,2,'新版本','edit',:uid)"
                ),
                {"id": new_version, "rid": ids_a["communication"], "uid": user_a},
            )
            db.execute(
                text("UPDATE communication_records SET current_version_no=2 WHERE id=:id"),
                {"id": ids_a["communication"]},
            )
            db.execute(
                text(
                    "INSERT INTO agent_jobs "
                    "(id,user_id,plan_id,task_type,target_type,target_id,status,payload,enqueue_key,finished_at) "
                    "VALUES (:id,:uid,:plan,'extract_commitments','communication_version',:target,'succeeded','{}'::jsonb,:key,now())"
                ),
                {
                    "id": uuid.uuid4(),
                    "uid": user_a,
                    "plan": ids_a["plan"],
                    "target": new_version,
                    "key": f"{_PREFIX}{uuid.uuid4()}",
                },
            )
            db.commit()

        historical = client.post(
            f"/api/v1/claims/{ids_a['claim']}/dispose",
            json=_body(ids_a["item"]),
            headers=_csrf(client),
        )
        assert historical.status_code == 409
        assert historical.json()["code"] == "STATE_ILLEGAL"
        foreign_claims = client.get(
            f"/api/v1/communications/{ids_b['communication']}/claims"
        )
        assert foreign_claims.status_code == 404
        assert foreign_claims.json()["code"] == "OVERREACH"


def _add_communication_round(
    client: TestClient,
    ids: dict[str, uuid.UUID],
    user_id: uuid.UUID,
    content: str,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    version_id = uuid.uuid4()
    job_id = uuid.uuid4()
    claim_id = uuid.uuid4()
    with client.app.state.session_factory() as db:
        current = db.execute(
            text("SELECT current_version_no FROM communication_records WHERE id=:id"),
            {"id": ids["communication"]},
        ).scalar_one()
        db.execute(
            text(
                "INSERT INTO communication_versions "
                "(id,record_id,version_no,content,change_type,created_by) "
                "VALUES (:id,:rid,:no,:content,'edit',:uid)"
            ),
            {
                "id": version_id,
                "rid": ids["communication"],
                "no": current + 1,
                "content": content,
                "uid": user_id,
            },
        )
        db.execute(
            text("UPDATE communication_records SET current_version_no=:no WHERE id=:id"),
            {"no": current + 1, "id": ids["communication"]},
        )
        db.execute(
            text(
                "INSERT INTO agent_jobs "
                "(id,user_id,plan_id,task_type,target_type,target_id,status,payload,enqueue_key,finished_at) "
                "VALUES (:id,:uid,:plan,'extract_commitments','communication_version',:target,'succeeded','{}'::jsonb,:key,now())"
            ),
            {
                "id": job_id,
                "uid": user_id,
                "plan": ids["plan"],
                "target": version_id,
                "key": f"{_PREFIX}{uuid.uuid4()}",
            },
        )
        db.execute(
            text(
                "INSERT INTO extracted_claims "
                "(id,property_id,source_type,communication_version_id,claim_type,content,excerpt,"
                "disposition,agent_job_id,content_hash) "
                "VALUES (:id,:pid,'communication',:vid,'commitment',:content,'原文摘录',"
                "'pending',:jid,:hash)"
            ),
            {
                "id": claim_id,
                "pid": ids["property"],
                "vid": version_id,
                "content": content,
                "jid": job_id,
                "hash": hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
            },
        )
        db.commit()
    return version_id, job_id, claim_id


def _new_claim(client: TestClient, ids: dict[str, uuid.UUID], content: str) -> uuid.UUID:
    with client.app.state.session_factory() as db:
        row = ExtractedClaim(
            property_id=ids["property"],
            source_type="communication",
            communication_version_id=ids["version"],
            claim_type="commitment",
            content=content,
            excerpt="原文摘录",
            disposition="pending",
            agent_job_id=ids["job"],
            content_hash=hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
        )
        db.add(row)
        db.commit()
        return row.id


def test_real_api_other_actions_and_issue_link(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, email = _register(client)
        ids = _seed(client, user_id, email)
        keep = _new_claim(client, ids, "保留条目")
        ignore = _new_claim(client, ids, "忽略条目")
        create = _new_claim(client, ids, "创建问题")
        link = _new_claim(client, ids, "关联问题")

        headers = _csrf(client)
        kept = client.post(
            f"/api/v1/claims/{keep}/dispose", json={"action": "keep"}, headers=headers
        )
        assert kept.status_code == 200, kept.text
        assert kept.json()["disposition"] == "kept"

        ignored = client.post(
            f"/api/v1/claims/{ignore}/dispose", json={"action": "ignore"}, headers=headers
        )
        assert ignored.status_code == 200, ignored.text
        assert ignored.json()["disposition"] == "ignored"

        created = client.post(
            f"/api/v1/claims/{create}/dispose", json={"action": "create_issue"}, headers=headers
        )
        assert created.status_code == 200, created.text
        assert created.json()["disposition"] == "issue_created"
        assert created.json()["resulting_item_id"] is None
        assert created.json()["resulting_issue_id"] is not None

        issue = client.post(
            f"/api/v1/properties/{ids['property']}/issues",
            json={"title": "关联目标"},
            headers=headers,
        )
        assert issue.status_code == 201, issue.text
        linked = client.post(
            f"/api/v1/claims/{link}/dispose",
            json={"action": "link_issue", "issue_id": issue.json()["id"]},
            headers=headers,
        )
        assert linked.status_code == 200, linked.text
        assert linked.json()["disposition"] == "issue_linked"
        assert linked.json()["resulting_issue_id"] == issue.json()["id"]


def test_claim_lists_current_round_and_explicit_history(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, email = _register(client)
        ids = _seed(client, user_id, email)
        version_id, job_id, claim_id = _add_communication_round(
            client, ids, user_id, "新版本承诺"
        )

        current = client.get(f"/api/v1/communications/{ids['communication']}/claims")
        assert current.status_code == 200, current.text
        body = current.json()
        assert body["total"] == 1
        assert body["current_job_id"] == str(job_id)
        assert [item["id"] for item in body["items"]] == [str(claim_id)]
        assert body["items"][0]["current_round"] is True
        assert body["items"][0]["agent_job_id"] == str(job_id)

        history = client.get(
            f"/api/v1/communications/{ids['communication']}/claims",
            params={"include_history": "true"},
        )
        assert history.status_code == 200, history.text
        rows = history.json()["items"]
        assert {row["id"] for row in rows} == {str(claim_id), str(ids["claim"])}
        by_id = {row["id"]: row for row in rows}
        assert by_id[str(claim_id)]["current_round"] is True
        assert by_id[str(ids["claim"])]["current_round"] is False

        old_version = client.get(
            f"/api/v1/communications/{ids['communication']}/claims",
            params={"version_id": str(ids["version"])},
        )
        assert old_version.status_code == 200, old_version.text
        assert [row["id"] for row in old_version.json()["items"]] == [str(ids["claim"])]
        assert old_version.json()["items"][0]["current_round"] is False

        old_job = client.get(
            f"/api/v1/communications/{ids['communication']}/claims",
            params={"include_history": "true", "job_id": str(ids["job"])},
        )
        assert old_job.status_code == 200, old_job.text
        assert [row["id"] for row in old_job.json()["items"]] == [str(ids["claim"])]

        pending = client.get(
            f"/api/v1/communications/{ids['communication']}/claims",
            params={"disposition": "pending"},
        )
        assert pending.status_code == 200
        assert [row["id"] for row in pending.json()["items"]] == [str(claim_id)]

        invalid = client.get(
            f"/api/v1/communications/{ids['communication']}/claims",
            params={"disposition": "unknown"},
        )
        assert invalid.status_code == 422
        assert invalid.json()["details"][0]["field"] == "disposition"


def test_claim_list_does_not_fall_back_to_old_success(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, email = _register(client)
        ids = _seed(client, user_id, email)
        with client.app.state.session_factory() as db:
            db.execute(
                text(
                    "INSERT INTO communication_versions "
                    "(id,record_id,version_no,content,change_type,created_by) "
                    "VALUES (:id,:rid,2,'尚未提取的新版本','edit',:uid)"
                ),
                {"id": uuid.uuid4(), "rid": ids["communication"], "uid": user_id},
            )
            db.execute(
                text("UPDATE communication_records SET current_version_no=2 WHERE id=:id"),
                {"id": ids["communication"]},
            )
            db.commit()

        current = client.get(f"/api/v1/communications/{ids['communication']}/claims")
        assert current.status_code == 200, current.text
        assert current.json()["items"] == []
        assert current.json()["total"] == 0
        assert current.json()["current_job_id"] is None

        history = client.get(
            f"/api/v1/communications/{ids['communication']}/claims",
            params={"include_history": "true"},
        )
        assert history.status_code == 200, history.text
        assert [row["id"] for row in history.json()["items"]] == [str(ids["claim"])]
        assert history.json()["items"][0]["current_round"] is False


def test_viewing_claim_lists_current_round_and_explicit_history(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, email = _register(client)
        ids = _seed(client, user_id, email)
        viewing_id = uuid.uuid4()
        old_obs = uuid.uuid4()
        new_obs = uuid.uuid4()
        old_job = uuid.uuid4()
        new_job = uuid.uuid4()
        old_claim = uuid.uuid4()
        new_claim = uuid.uuid4()
        with client.app.state.session_factory() as db:
            db.execute(
                text(
                    "INSERT INTO viewing_records (id,property_id,viewed_at,checklist) "
                    "VALUES (:id,:pid,now(),'[]'::jsonb)"
                ),
                {"id": viewing_id, "pid": ids["property"]},
            )
            for obs_id, content in ((old_obs, "旧观察"), (new_obs, "新观察")):
                db.execute(
                    text(
                        "INSERT INTO viewing_observations "
                        "(id,viewing_record_id,content,observed_at) "
                        "VALUES (:id,:vid,:content,now())"
                    ),
                    {"id": obs_id, "vid": viewing_id, "content": content},
                )
            for job_id, finished in (
                (old_job, "now() - interval '1 minute'"),
                (new_job, "now()"),
            ):
                db.execute(
                    text(
                        "INSERT INTO agent_jobs "
                        "(id,user_id,plan_id,task_type,target_type,target_id,status,payload,enqueue_key,finished_at) "
                        "VALUES (:id,:uid,:plan,'organize_observation','viewing_record',:target,'succeeded','{}'::jsonb,:key,"
                        + finished
                        + ")"
                    ),
                    {
                        "id": job_id,
                        "uid": user_id,
                        "plan": ids["plan"],
                        "target": viewing_id,
                        "key": f"{_PREFIX}{uuid.uuid4()}",
                    },
                )
            for claim_id, obs_id, job_id, content in (
                (old_claim, old_obs, old_job, "旧观察承诺"),
                (new_claim, new_obs, new_job, "新观察承诺"),
            ):
                db.execute(
                    text(
                        "INSERT INTO extracted_claims "
                        "(id,property_id,source_type,viewing_observation_id,claim_type,content,excerpt,"
                        "disposition,agent_job_id,content_hash) "
                        "VALUES (:id,:pid,'viewing_observation',:oid,'commitment',:content,'原文摘录',"
                        "'pending',:jid,:hash)"
                    ),
                    {
                        "id": claim_id,
                        "pid": ids["property"],
                        "oid": obs_id,
                        "content": content,
                        "jid": job_id,
                        "hash": hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
                    },
                )
            db.commit()

        current = client.get(f"/api/v1/viewings/{viewing_id}/claims")
        assert current.status_code == 200, current.text
        assert current.json()["current_job_id"] == str(new_job)
        assert [row["id"] for row in current.json()["items"]] == [str(new_claim)]
        assert current.json()["items"][0]["source_id"] == str(new_obs)
        assert current.json()["items"][0]["current_round"] is True

        history = client.get(
            f"/api/v1/viewings/{viewing_id}/claims",
            params={"include_history": "true"},
        )
        assert history.status_code == 200, history.text
        rows = history.json()["items"]
        assert {row["id"] for row in rows} == {str(old_claim), str(new_claim)}
        assert {row["current_round"] for row in rows} == {True, False}
