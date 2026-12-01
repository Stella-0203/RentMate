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
    registered = set(Base.metadata.tables)
    assert {"users", "user_sessions", "rental_plans", "agent_jobs"} <= registered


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
    assert script.get_heads() == ["0007_issues"]
    revision = script.get_revision("0002_sprint2_core_tables")
    assert revision is not None
    assert revision.down_revision == "0001_sprint0_base"
    current = script.get_revision("0003_information_items")
    assert current is not None
    assert current.down_revision == "0002_sprint2_core_tables"
    history = script.get_revision("0004_history_append_only")
    assert history is not None
    assert history.down_revision == "0003_information_items"
    latest = script.get_revision("0005_parse_status_length")
    assert latest is not None
    assert latest.down_revision == "0004_history_append_only"
    communication = script.get_revision("0006_communication_records")
    assert communication is not None
    assert communication.down_revision == "0005_parse_status_length"
    issues = script.get_revision("0007_issues")
    assert issues is not None
    assert issues.down_revision == "0006_communication_records"


def test_history_migration_protects_and_reverses() -> None:
    source = Path("alembic/versions/0004_history_append_only.py").read_text(encoding="utf-8")
    assert "BEFORE UPDATE OR DELETE" in source
    assert "rentmate.history_maintenance" in source
    assert "set_config" not in source
    assert "DROP TRIGGER IF EXISTS trg_information_history_append_only" in source
    assert "DROP FUNCTION IF EXISTS reject_information_history_mutation" in source


def test_parse_status_migration_widens_without_rewriting_0002() -> None:
    original = Path("alembic/versions/0002_sprint2_core_tables.py").read_text(encoding="utf-8")
    widened = Path("alembic/versions/0005_parse_status_length.py").read_text(encoding="utf-8")
    assert "sa.String(length=16)" in original
    assert "0005" not in original
    assert 'down_revision: str | None = "0004_history_append_only"' in widened
    assert "sa.String(length=32)" in widened
    assert "char_length(parse_status) > 16" in widened
    assert "CheckConstraint" not in widened


def test_migration_does_not_call_create_all() -> None:
    source = Path("alembic/versions/0001_sprint0_base.py").read_text(encoding="utf-8")
    assert "create_all" not in source
    for name in ("users", "user_sessions", "rental_plans", "agent_jobs"):
        assert name in source
