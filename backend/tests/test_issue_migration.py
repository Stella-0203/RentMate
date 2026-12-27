"""M09 migration and append-only behavior on the isolated rentmate_test DB.

These tests require:
- DATABASE_URL points at database named rentmate_test;
- the database is at Alembic revision 0008_issues.
The module fails rather than silently touching a development database.
"""

import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError


@pytest.fixture(scope="module")
def engine():
    url = os.environ.get("DATABASE_URL")
    assert url, "DATABASE_URL must be set for M09 migration tests"
    engine = create_engine(url, pool_pre_ping=True)
    with engine.connect() as connection:
        database = connection.execute(text("SELECT current_database()")).scalar_one()
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    if database != "rentmate_test":
        pytest.fail(f"M09 tests must run on rentmate_test, got {database}")
    if version not in {"0008_issues", "0009_material_stored_status", "0010_extracted_claims", "0011_verification", "0012_verification_recheck", "0013_contract_job_unique", "0014_comparison", "0015_comparison_idempotency", "0016_role_grants", "0017_extract_job_active", "0018_ai_task_authorization"}:
        pytest.fail(f"M09 tests require 0008_issues or newer, got {version}")
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def seeded(engine):
    user_id = uuid.uuid4()
    plan_id = uuid.uuid4()
    property_id = uuid.uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO users (id, email, password_hash, display_name, role, status)
                VALUES (:id, :email, 'test-only-not-a-real-hash', 'M09 Tester', 'user', 'active')
                """
            ),
            {"id": user_id, "email": f"m09-{user_id}@example.com"},
        )
        connection.execute(
            text("INSERT INTO rental_plans (id, user_id, name) VALUES (:id, :user_id, 'm09-plan')"),
            {"id": plan_id, "user_id": user_id},
        )
        connection.execute(
            text("INSERT INTO properties (id, plan_id, name) VALUES (:id, :plan_id, 'm09-property')"),
            {"id": property_id, "plan_id": plan_id},
        )
    try:
        yield {"user_id": user_id, "plan_id": plan_id, "property_id": property_id}
    finally:
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('rentmate.history_maintenance', 'on', true)"))
            connection.execute(
                text("DELETE FROM issue_logs WHERE issue_id IN (SELECT id FROM issues WHERE property_id = :pid)"),
                {"pid": property_id},
            )
            connection.execute(
                text("DELETE FROM issue_links WHERE issue_id IN (SELECT id FROM issues WHERE property_id = :pid)"),
                {"pid": property_id},
            )
            connection.execute(text("DELETE FROM issues WHERE property_id = :pid"), {"pid": property_id})
            connection.execute(text("DELETE FROM properties WHERE id = :id"), {"id": property_id})
            connection.execute(text("DELETE FROM rental_plans WHERE id = :id"), {"id": plan_id})
            connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})


def _insert_issue(engine, seeded, *, origin="manual", status=None) -> uuid.UUID:
    issue_id = uuid.uuid4()
    with engine.begin() as connection:
        if status is None:
            connection.execute(
                text(
                    """
                    INSERT INTO issues (id, property_id, title, origin, created_by)
                    VALUES (:id, :pid, 'm09 issue', :origin, :uid)
                    """
                ),
                {"id": issue_id, "pid": seeded["property_id"], "origin": origin, "uid": seeded["user_id"]},
            )
        else:
            connection.execute(
                text(
                    """
                    INSERT INTO issues (id, property_id, title, status, origin, created_by)
                    VALUES (:id, :pid, 'm09 issue', :status, :origin, :uid)
                    """
                ),
                {
                    "id": issue_id,
                    "pid": seeded["property_id"],
                    "status": status,
                    "origin": origin,
                    "uid": seeded["user_id"],
                },
            )
    return issue_id


def _insert_log(engine, seeded, issue_id: uuid.UUID) -> int:
    with engine.begin() as connection:
        return connection.execute(
            text(
                """
                INSERT INTO issue_logs (issue_id, content, actor_user_id)
                VALUES (:iid, 'm09 log', :uid)
                RETURNING id
                """
            ),
            {"iid": issue_id, "uid": seeded["user_id"]},
        ).scalar_one()


def _insert_link(engine, issue_id: uuid.UUID, target_id: uuid.UUID) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO issue_links (issue_id, target_type, target_id)
                VALUES (:iid, 'information_item', :tid)
                """
            ),
            {"iid": issue_id, "tid": target_id},
        )


def test_migration_objects_exist(engine) -> None:
    with engine.connect() as connection:
        function = connection.execute(
            text("SELECT proname FROM pg_proc WHERE proname = 'reject_issue_log_mutation'")
        ).scalar_one_or_none()
        trigger = connection.execute(
            text(
                """
                SELECT tgname FROM pg_trigger
                WHERE tgname = 'trg_issue_logs_append_only' AND NOT tgisinternal
                """
            )
        ).scalar_one_or_none()
    assert function == "reject_issue_log_mutation"
    assert trigger == "trg_issue_logs_append_only"


def test_issue_log_update_is_rejected(engine, seeded) -> None:
    issue_id = _insert_issue(engine, seeded)
    log_id = _insert_log(engine, seeded, issue_id)
    with pytest.raises(DBAPIError) as error:
        with engine.begin() as connection:
            connection.execute(
                text("UPDATE issue_logs SET content = 'changed' WHERE id = :id"),
                {"id": log_id},
            )
    assert "append-only" in str(error.value)


def test_issue_log_delete_is_rejected(engine, seeded) -> None:
    issue_id = _insert_issue(engine, seeded)
    log_id = _insert_log(engine, seeded, issue_id)
    with pytest.raises(DBAPIError) as error:
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM issue_logs WHERE id = :id"), {"id": log_id})
    assert "append-only" in str(error.value)


def test_issue_delete_with_log_is_blocked_by_trigger(engine, seeded) -> None:
    issue_id = _insert_issue(engine, seeded)
    _insert_log(engine, seeded, issue_id)
    with pytest.raises(DBAPIError) as error:
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM issues WHERE id = :id"), {"id": issue_id})
    assert "append-only" in str(error.value)


def test_maintenance_flag_allows_log_and_issue_delete(engine, seeded) -> None:
    issue_id = _insert_issue(engine, seeded)
    _insert_log(engine, seeded, issue_id)
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('rentmate.history_maintenance', 'on', true)"))
        connection.execute(text("DELETE FROM issue_logs WHERE issue_id = :id"), {"id": issue_id})
        connection.execute(text("DELETE FROM issues WHERE id = :id"), {"id": issue_id})
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT count(*) FROM issues WHERE id = :id"), {"id": issue_id}
        ).scalar_one() == 0


def test_user_delete_set_null_is_blocked_by_append_only(engine, seeded) -> None:
    """The actor_user_id SET NULL action is an UPDATE, so the trigger blocks it."""
    actor_id = uuid.uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO users (id, email, password_hash, display_name, role, status)
                VALUES (:id, :email, 'test-only-not-a-real-hash', 'M09 Actor', 'user', 'active')
                """
            ),
            {"id": actor_id, "email": f"m09-actor-{actor_id}@example.com"},
        )
    issue_id = _insert_issue(engine, seeded)
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO issue_logs (issue_id, content, actor_user_id)
                VALUES (:iid, 'actor log', :actor)
                """
            ),
            {"iid": issue_id, "actor": actor_id},
        )
    try:
        with pytest.raises(DBAPIError) as error:
            with engine.begin() as connection:
                connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": actor_id})
        assert "append-only" in str(error.value)
    finally:
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('rentmate.history_maintenance', 'on', true)"))
            connection.execute(text("DELETE FROM issue_logs WHERE issue_id = :id"), {"id": issue_id})
            connection.execute(text("DELETE FROM issues WHERE id = :id"), {"id": issue_id})
            connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": actor_id})


def test_issue_link_cascades_with_issue(engine, seeded) -> None:
    issue_id = _insert_issue(engine, seeded)
    _insert_link(engine, issue_id, uuid.uuid4())
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM issues WHERE id = :id"), {"id": issue_id})
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT count(*) FROM issue_links WHERE issue_id = :id"), {"id": issue_id}
        ).scalar_one() == 0


def test_duplicate_issue_link_is_rejected(engine, seeded) -> None:
    issue_id = _insert_issue(engine, seeded)
    target_id = uuid.uuid4()
    _insert_link(engine, issue_id, target_id)
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO issue_links (issue_id, target_type, target_id)
                    VALUES (:iid, 'information_item', :tid)
                    """
                ),
                {"iid": issue_id, "tid": target_id},
            )


def test_invalid_status_and_origin_are_rejected(engine, seeded) -> None:
    with pytest.raises(DBAPIError):
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO issues (property_id, title, status, origin, created_by)
                    VALUES (:pid, 'bad', 'archived', 'manual', :uid)
                    """
                ),
                {"pid": seeded["property_id"], "uid": seeded["user_id"]},
            )
    with pytest.raises(DBAPIError):
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO issues (property_id, title, status, origin, created_by)
                    VALUES (:pid, 'bad', 'tracking', 'imported', :uid)
                    """
                ),
                {"pid": seeded["property_id"], "uid": seeded["user_id"]},
            )


def test_resolved_requires_resolved_at(engine, seeded) -> None:
    with pytest.raises(DBAPIError):
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO issues (property_id, title, status, origin, created_by)
                    VALUES (:pid, 'bad', 'resolved', 'manual', :uid)
                    """
                ),
                {"pid": seeded["property_id"], "uid": seeded["user_id"]},
            )


def test_origin_has_no_database_default(engine, seeded) -> None:
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO issues (property_id, title, created_by)
                    VALUES (:pid, 'no origin', :uid)
                    """
                ),
                {"pid": seeded["property_id"], "uid": seeded["user_id"]},
            )
