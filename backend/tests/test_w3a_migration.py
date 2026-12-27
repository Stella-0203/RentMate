"""0017 active-extract migration roundtrip and duplicate refusal."""

import os
import subprocess
import sys
import uuid
from pathlib import Path

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
_INDEX = "ux_agent_jobs_extract_target_active"


def _run(database_url: str, *args: str) -> subprocess.CompletedProcess[str]:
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


def _database_url(name: str) -> str:
    return (
        make_url(os.environ["DATABASE_URL"])
        .set(database=name)
        .render_as_string(hide_password=False)
    )


def test_0017_roundtrip_and_duplicate_active_refusal() -> None:
    name = f"rentmate_w3a_migration_{uuid.uuid4().hex[:12]}"
    url = _database_url(name)
    admin_url = make_url(os.environ["DATABASE_URL"]).set(database="postgres")
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    engine = None
    try:
        with admin.connect() as connection:
            connection.execute(text(f'CREATE DATABASE "{name}"'))

        upgraded = _run(url, "upgrade", "head")
        assert upgraded.returncode == 0, upgraded.stderr
        engine = create_engine(url)
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one() == "0018_ai_task_authorization"
        assert _INDEX in {index["name"] for index in inspect(engine).get_indexes("agent_jobs")}

        downgraded = _run(url, "downgrade", "0016_role_grants")
        assert downgraded.returncode == 0, downgraded.stderr
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one() == "0016_role_grants"
        assert _INDEX not in {index["name"] for index in inspect(engine).get_indexes("agent_jobs")}

        # Seed a duplicate active pair at 0016; 0017 must refuse, not clean it.
        user_id = uuid.uuid4()
        target_id = uuid.uuid4()
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO users (id,email,password_hash,display_name,role,status) "
                    "VALUES (:id,:email,'test-only-not-a-real-hash','W3 Migration','user','active')"
                ),
                {"id": user_id, "email": f"w3a-{user_id}@example.com"},
            )
            for key in ("duplicate-a", "duplicate-b"):
                connection.execute(
                    text(
                        "INSERT INTO agent_jobs "
                        "(user_id,task_type,target_type,target_id,status,attempt,max_attempts,payload,enqueue_key) "
                        "VALUES (:uid,'extract_material','material',:tid,'queued',0,3,'{}'::jsonb,:key)"
                    ),
                    {"uid": user_id, "tid": target_id, "key": key},
                )

        refused = _run(url, "upgrade", "head")
        assert refused.returncode != 0
        assert "duplicate active jobs" in (refused.stderr + refused.stdout)
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one() == "0016_role_grants"
            assert connection.execute(
                text("SELECT count(*) FROM agent_jobs WHERE target_id=:tid"),
                {"tid": target_id},
            ).scalar_one() == 2

        with engine.begin() as connection:
            connection.execute(text("DELETE FROM agent_jobs WHERE target_id=:tid"), {"tid": target_id})
        fixed = _run(url, "upgrade", "head")
        assert fixed.returncode == 0, fixed.stderr
        assert _INDEX in {index["name"] for index in inspect(engine).get_indexes("agent_jobs")}
    finally:
        if engine is not None:
            engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()
