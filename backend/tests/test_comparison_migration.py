"""M10 comparison schema tests against real PostgreSQL."""

import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from tests import _m10_support as support

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
_TABLES = {
    "comparison_plans",
    "comparison_plan_properties",
    "comparison_dimensions",
    "comparison_results",
    "comparison_summaries",
}


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _engine():
    return create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)


def _seed(tmp_path, user):
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        plan = client.post(
            "/api/v1/plans",
            json={"name": f"{support.PLAN_PREFIX}migration-{uuid.uuid4().hex[:6]}"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert plan.status_code == 201, plan.text
        comparison = client.post(
            f"/api/v1/plans/{plan.json()['id']}/comparisons",
            json={"name": "迁移验收"},
            headers=support.csrf_headers(),
            cookies=support.csrf_cookies(),
        )
        assert comparison.status_code == 201, comparison.text
    return uuid.UUID(plan.json()["id"]), uuid.UUID(comparison.json()["id"])


def _insert_result(engine, comparison_id, *, snapshot: str = '{"rows": []}') -> str:
    with engine.begin() as db:
        return str(
            db.execute(
                text(
                    """
                    INSERT INTO comparison_results
                      (comparison_plan_id, created_by, input_fingerprint, snapshot)
                    VALUES
                      (:cid, (SELECT created_by FROM comparison_plans WHERE id = :cid),
                       'fp', CAST(:snapshot AS jsonb))
                    RETURNING id
                    """
                ),
                {"cid": comparison_id, "snapshot": snapshot},
            ).scalar_one()
        )


def test_0014_tables_columns_and_indexes(tmp_path):
    user = support.new_user()
    _seed(tmp_path, user)
    engine = _engine()
    try:
        inspector = inspect(engine)
        assert _TABLES <= set(inspector.get_table_names())

        result_columns = {column["name"] for column in inspector.get_columns("comparison_results")}
        assert result_columns == {
            "id",
            "comparison_plan_id",
            "created_by",
            "input_fingerprint",
            "snapshot",
            "snapshot_version",
            "stale_at",
            "stale_reason",
            "idempotency_key",
            "request_hash",
            "created_at",
        }
        assert "request_hash" in result_columns

        dimension_columns = {column["name"] for column in inspector.get_columns("comparison_dimensions")}
        assert "updated_at" not in dimension_columns
        assert "condition_label" not in dimension_columns

        indexes = {
            index["name"] for index in inspector.get_indexes("comparison_results")
        }
        assert "ix_comparison_results_plan_id_created_at" in indexes
        assert "ux_comparison_results_created_by_idempotency_key" in indexes
        assert {
            index["name"] for index in inspector.get_indexes("comparison_plans")
        } >= {"ix_comparison_plans_plan_id_created_at"}
        assert {
            index["name"] for index in inspector.get_indexes("comparison_dimensions")
        } >= {"ix_comparison_dimensions_plan_id_sort_order"}
        assert {
            index["name"] for index in inspector.get_indexes("comparison_summaries")
        } >= {"ix_comparison_summaries_result_id_created_at"}
        assert {
            index["name"] for index in inspector.get_indexes("comparison_plan_properties")
        } >= {"ix_comparison_plan_properties_property_id"}
        checks = {
            check["name"]
            for check in inspector.get_check_constraints("comparison_results")
        }
        assert "ck_comparison_results_idempotency_pair" in checks
    finally:
        engine.dispose()


def test_0014_check_and_foreign_key_actions(tmp_path):
    user = support.new_user()
    plan_id, comparison_id = _seed(tmp_path, user)

    engine = _engine()
    try:
        with engine.connect() as db:
            assert db.execute(
                text(
                    "SELECT version_num FROM alembic_version"
                )
            ).scalar_one() == "0015_comparison_idempotency"

        with pytest.raises(IntegrityError):
            with engine.begin() as db:
                db.execute(
                    text(
                        """
                        INSERT INTO comparison_dimensions
                          (comparison_plan_id, name, source, sort_order)
                        VALUES (:cid, '非法来源', 'bogus', 0)
                        """
                    ),
                    {"cid": comparison_id},
                )

        with pytest.raises(IntegrityError):
            with engine.begin() as db:
                db.execute(
                    text(
                        """
                        INSERT INTO comparison_dimensions
                          (comparison_plan_id, name, source, sort_order)
                        VALUES (:cid, '非法排序', 'custom', -1)
                        """
                    ),
                    {"cid": comparison_id},
                )

        with pytest.raises(IntegrityError):
            _insert_result(engine, comparison_id, snapshot="[]")

        result_id = _insert_result(engine, comparison_id)
        with engine.begin() as db:
            db.execute(
                text(
                    """
                    INSERT INTO comparison_summaries (result_id, summary_text)
                    VALUES (:rid, '摘要')
                    """
                ),
                {"rid": result_id},
            )

        with engine.begin() as db:
            db.execute(
                text("DELETE FROM comparison_results WHERE id = :rid"),
                {"rid": result_id},
            )
            assert db.execute(
                text(
                    "SELECT count(*) FROM comparison_summaries WHERE result_id = :rid"
                ),
                {"rid": result_id},
            ).scalar_one() == 0

        second_result = _insert_result(engine, comparison_id)
        with engine.begin() as db:
            db.execute(
                text(
                    "INSERT INTO comparison_summaries (result_id, summary_text) "
                    "VALUES (:rid, '摘要')"
                ),
                {"rid": second_result},
            )

        with pytest.raises(IntegrityError):
            with engine.begin() as db:
                db.execute(
                    text("DELETE FROM rental_plans WHERE id = :pid"), {"pid": plan_id}
                )

        with engine.begin() as db:
            db.execute(
                text("DELETE FROM comparison_plans WHERE id = :cid"),
                {"cid": comparison_id},
            )
            assert db.execute(
                text("SELECT count(*) FROM comparison_results WHERE comparison_plan_id = :cid"),
                {"cid": comparison_id},
            ).scalar_one() == 0
    finally:
        engine.dispose()


def test_0014_composite_primary_key_and_snapshot_check(tmp_path):
    user = support.new_user()
    plan_id, comparison_id = _seed(tmp_path, user)

    engine = _engine()
    try:
        with support.api_client(tmp_path, user) as client:
            property_row = client.post(
                f"/api/v1/plans/{plan_id}/properties",
                json={"name": "迁移房源"},
                headers=support.csrf_headers(),
                cookies=support.csrf_cookies(),
            )
            assert property_row.status_code == 201, property_row.text
            property_id = property_row.json()["id"]

        with engine.begin() as db:
            db.execute(
                text(
                    "INSERT INTO comparison_plan_properties (comparison_plan_id, property_id) "
                    "VALUES (:cid, :pid)"
                ),
                {"cid": comparison_id, "pid": property_id},
            )
        with pytest.raises(IntegrityError):
            with engine.begin() as db:
                db.execute(
                    text(
                        "INSERT INTO comparison_plan_properties (comparison_plan_id, property_id) "
                        "VALUES (:cid, :pid)"
                    ),
                    {"cid": comparison_id, "pid": property_id},
                )

        with pytest.raises(IntegrityError):
            _insert_result(engine, comparison_id, snapshot='"not-an-object"')
    finally:
        engine.dispose()


def test_0015_idempotency_pair_unique_per_user(tmp_path):
    user = support.new_user()
    _plan_id, comparison_id = _seed(tmp_path, user)
    other = support.new_user()
    support.provision_user(other)

    engine = _engine()
    key = "m10b-key-001"
    digest = "a" * 64

    def _insert(created_by, *, key_value=key, request_hash=digest):
        with engine.begin() as db:
            return db.execute(
                text(
                    """
                    INSERT INTO comparison_results
                      (comparison_plan_id, created_by, input_fingerprint, snapshot,
                       idempotency_key, request_hash)
                    VALUES
                      (:cid, :uid, 'fp', '{"rows": []}'::jsonb, :key, :hash)
                    RETURNING id
                    """
                ),
                {
                    "cid": comparison_id,
                    "uid": created_by,
                    "key": key_value,
                    "hash": request_hash,
                },
            ).scalar_one()

    try:
        first = _insert(user.id)
        with pytest.raises(IntegrityError):
            _insert(user.id)
        assert _insert(other.id) != first

        with pytest.raises(IntegrityError):
            with engine.begin() as db:
                db.execute(
                    text(
                        """
                        INSERT INTO comparison_results
                          (comparison_plan_id, created_by, input_fingerprint, snapshot,
                           idempotency_key, request_hash)
                        VALUES
                          (:cid, :uid, 'fp', '{"rows": []}'::jsonb, :key, NULL)
                        """
                    ),
                    {"cid": comparison_id, "uid": user.id, "key": "m10b-key-002"},
                )
        with pytest.raises(IntegrityError):
            with engine.begin() as db:
                db.execute(
                    text(
                        """
                        INSERT INTO comparison_results
                          (comparison_plan_id, created_by, input_fingerprint, snapshot,
                           idempotency_key, request_hash)
                        VALUES
                          (:cid, :uid, 'fp', '{"rows": []}'::jsonb, NULL, :hash)
                        """
                    ),
                    {"cid": comparison_id, "uid": user.id, "hash": digest},
                )
    finally:
        engine.dispose()


def _run_alembic(database_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["DATABASE_URL"] = database_url
    env["DATABASE_URL_MIGRATOR"] = database_url
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=_BACKEND_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


def test_0015_downgrade_refuses_keyed_results_and_empty_roundtrip():
    name = f"rentmate_m10b_migration_{uuid.uuid4().hex[:12]}"
    temp_url = (
        make_url(os.environ["DATABASE_URL"])
        .set(database=name)
        .render_as_string(hide_password=False)
    )
    admin = create_engine(
        make_url(os.environ["DATABASE_URL"]).set(database="postgres"),
        isolation_level="AUTOCOMMIT",
    )
    try:
        with admin.connect() as db:
            db.execute(text(f'CREATE DATABASE "{name}"'))

        upgraded = _run_alembic(temp_url, "upgrade", "head")
        assert upgraded.returncode == 0, upgraded.stderr

        user_id = uuid.uuid4()
        plan_id = uuid.uuid4()
        comparison_id = uuid.uuid4()
        engine = create_engine(temp_url, pool_pre_ping=True)
        try:
            with engine.begin() as db:
                db.execute(
                    text(
                        "INSERT INTO users (id,email,password_hash,display_name,role,status) "
                        "VALUES (:id,:email,'test-only-not-a-real-hash','M10 Migration','user','active')"
                    ),
                    {"id": user_id, "email": f"m10b-{user_id}@example.com"},
                )
                db.execute(
                    text(
                        "INSERT INTO rental_plans (id,user_id,name) VALUES (:id,:uid,'m10b-migration')"
                    ),
                    {"id": plan_id, "uid": user_id},
                )
                db.execute(
                    text(
                        "INSERT INTO comparison_plans (id,plan_id,name,created_by) "
                        "VALUES (:id,:pid,'m10b',:uid)"
                    ),
                    {"id": comparison_id, "pid": plan_id, "uid": user_id},
                )
                db.execute(
                    text(
                        """
                        INSERT INTO comparison_results
                          (comparison_plan_id, created_by, input_fingerprint, snapshot,
                           idempotency_key, request_hash)
                        VALUES (:cid, :uid, 'fp', '{"rows": []}'::jsonb,
                                'm10b-migration-key', :hash)
                        """
                    ),
                    {
                        "cid": comparison_id,
                        "uid": user_id,
                        "hash": "b" * 64,
                    },
                )

            refused = _run_alembic(temp_url, "downgrade", "0014_comparison")
            assert refused.returncode != 0
            assert "cannot downgrade 0015_comparison_idempotency" in (
                refused.stderr + refused.stdout
            )

            with engine.begin() as db:
                db.execute(text("DELETE FROM comparison_results"))
            empty = _run_alembic(temp_url, "downgrade", "0014_comparison")
            assert empty.returncode == 0, empty.stderr
            columns = {
                column["name"]
                for column in inspect(engine).get_columns("comparison_results")
            }
            assert "idempotency_key" not in columns
            assert "request_hash" not in columns

            reupgraded = _run_alembic(temp_url, "upgrade", "head")
            assert reupgraded.returncode == 0, reupgraded.stderr
            columns = {
                column["name"]
                for column in inspect(engine).get_columns("comparison_results")
            }
            assert {"idempotency_key", "request_hash"} <= columns
        finally:
            engine.dispose()
    finally:
        with admin.connect() as db:
            db.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname=:name AND pid <> pg_backend_pid()"
                ),
                {"name": name},
            )
            db.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        admin.dispose()
