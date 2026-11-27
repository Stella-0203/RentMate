from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

from app.db.base import Base
from app.db.models import import_all_models
from app.modules.agent.models import AgentJob
from app.modules.identity.models import User, UserSession
from app.modules.planning.models import RentalPlan

import_all_models()


def test_sprint0_tables_are_registered() -> None:
    assert set(Base.metadata.tables) == {"users", "user_sessions", "rental_plans", "agent_jobs"}


def test_sessions_and_jobs_do_not_invent_updated_at() -> None:
    assert "updated_at" in User.__table__.columns
    assert "updated_at" not in UserSession.__table__.columns
    assert "updated_at" not in AgentJob.__table__.columns
    assert "status" not in RentalPlan.__table__.columns


def test_foreign_key_delete_actions_match_the_design() -> None:
    session_fk = next(iter(UserSession.__table__.foreign_keys))
    plan_user_fk = next(iter(RentalPlan.__table__.foreign_keys))
    job_fks = {fk.parent.name: fk.ondelete for fk in AgentJob.__table__.foreign_keys}
    assert session_fk.ondelete == "CASCADE"
    assert plan_user_fk.ondelete == "RESTRICT"
    assert job_fks == {"user_id": "RESTRICT", "plan_id": "SET NULL"}


def test_alembic_reads_the_sprint0_head() -> None:
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)
    assert script.get_heads() == ["0001_sprint0_base"]


def test_migration_does_not_call_create_all() -> None:
    source = Path("alembic/versions/0001_sprint0_base.py").read_text(encoding="utf-8")
    assert "create_all" not in source
    for name in ("users", "user_sessions", "rental_plans", "agent_jobs"):
        assert name in source
