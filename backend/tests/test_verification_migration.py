"""M08 0011/0012 migration: upgrade, data-protected downgrade, empty downgrade.

Uses an isolated temporary database so the shared rentmate_test schema and
other suites are not downgraded. Requires the local PostgreSQL user to have
CREATEDB (the existing rentmate_test role does).
"""

import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
_NAME = f"rentmate_m08_migration_{uuid.uuid4().hex[:12]}"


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


def _admin_engine():
    base = make_url(os.environ["DATABASE_URL"])
    return create_engine(
        base.set(database="postgres"),
        isolation_level="AUTOCOMMIT",
    )


def _create_database(admin, name: str) -> None:
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))


def _drop_database(admin, name: str) -> None:
    with admin.connect() as connection:
        connection.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname=:name AND pid <> pg_backend_pid()"
            ),
            {"name": name},
        )
        connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))


def _seed_one_task(engine) -> None:
    ids = {name: uuid.uuid4() for name in ("user", "plan", "property", "material", "task")}
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO users (id,email,password_hash,display_name,role,status) "
                "VALUES (:id,:email,'test-only-not-a-real-hash','M08 Migration','user','active')"
            ),
            {"id": ids["user"], "email": f"m08-migration-{ids['user']}@example.com"},
        )
        connection.execute(
            text("INSERT INTO rental_plans (id,user_id,name) VALUES (:id,:uid,'m08-migration')"),
            {"id": ids["plan"], "uid": ids["user"]},
        )
        connection.execute(
            text("INSERT INTO properties (id,plan_id,name) VALUES (:id,:pid,'m08-migration')"),
            {"id": ids["property"], "pid": ids["plan"]},
        )
        connection.execute(
            text(
                "INSERT INTO materials "
                "(id,plan_id,title,material_type,origin,content_text,parsed_text,"
                "mime_type,byte_size,checksum_sha256,parse_status,uploaded_by) "
                "VALUES (:id,:plan,'contract.txt','text','upload','合同','合同',"
                "'text/plain',6,:hash,'parsed',:uid)"
            ),
            {
                "id": ids["material"],
                "plan": ids["plan"],
                "hash": uuid.uuid4().hex + uuid.uuid4().hex,
                "uid": ids["user"],
            },
        )
        connection.execute(
            text(
                "INSERT INTO verification_tasks "
                "(id,property_id,contract_material_id,created_by) "
                "VALUES (:id,:property,:material,:user)"
            ),
            {
                "id": ids["task"],
                "property": ids["property"],
                "material": ids["material"],
                "user": ids["user"],
            },
        )


def test_0011_upgrade_data_downgrade_and_empty_downgrade() -> None:
    admin = _admin_engine()
    temp_url = make_url(os.environ["DATABASE_URL"]).set(
        database=_NAME
    ).render_as_string(hide_password=False)
    engine = None
    try:
        _create_database(admin, _NAME)

        upgraded = _run_alembic(temp_url, "upgrade", "head")
        assert upgraded.returncode == 0, upgraded.stderr
        engine = create_engine(temp_url, pool_pre_ping=True)
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert {"verification_tasks", "verification_items"} <= tables
        task_indexes = {
            index["name"]: index for index in inspector.get_indexes("verification_tasks")
        }
        assert task_indexes["ux_verification_tasks_unfinished_material"]["unique"] is True
        assert "completed_at IS NULL" in str(
            task_indexes["ux_verification_tasks_unfinished_material"]["dialect_options"][
                "postgresql_where"
            ]
        ) and "closed_at IS NULL" in str(
            task_indexes["ux_verification_tasks_unfinished_material"]["dialect_options"][
                "postgresql_where"
            ]
        )
        item_checks = {
            check["name"] for check in inspector.get_check_constraints("verification_items")
        }
        assert "ck_verification_items_archive_link_id" in item_checks
        assert "ck_verification_items_unlinked_text_match" in item_checks

        _seed_one_task(engine)
        with engine.connect() as connection:
            version = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            assert version == "0015_comparison_idempotency"

        with engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE verification_tasks SET closed_at=now(), "
                    "closed_reason='user_recheck' WHERE id IN "
                    "(SELECT id FROM verification_tasks)"
                )
            )
        closed_refused = _run_alembic(temp_url, "downgrade", "0010_extracted_claims")
        assert closed_refused.returncode != 0
        assert "cannot downgrade 0012_verification_recheck" in (
            closed_refused.stderr + closed_refused.stdout
        )
        with engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE verification_tasks SET closed_at=NULL, closed_reason=NULL"
                )
            )

        refused = _run_alembic(temp_url, "downgrade", "0010_extracted_claims")
        assert refused.returncode != 0
        assert "cannot downgrade 0011_verification" in (
            refused.stderr + refused.stdout
        )
        with engine.connect() as connection:
            version = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            assert version == "0015_comparison_idempotency"
            assert connection.execute(
                text("SELECT count(*) FROM verification_tasks")
            ).scalar_one() == 1

        with engine.begin() as connection:
            connection.execute(text("DELETE FROM verification_tasks"))

        empty = _run_alembic(temp_url, "downgrade", "0010_extracted_claims")
        assert empty.returncode == 0, empty.stderr
        inspector = inspect(engine)
        assert "verification_tasks" not in set(inspector.get_table_names())
        assert "verification_items" not in set(inspector.get_table_names())
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one() == "0010_extracted_claims"

        reupgraded = _run_alembic(temp_url, "upgrade", "head")
        assert reupgraded.returncode == 0, reupgraded.stderr
        assert {"verification_tasks", "verification_items"} <= set(
            inspect(engine).get_table_names()
        )
    finally:
        if engine is not None:
            engine.dispose()
        _drop_database(admin, _NAME)
        admin.dispose()
