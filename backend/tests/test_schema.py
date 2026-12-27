from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import CheckConstraint

from app.db.base import Base
from app.db.models import import_all_models
from app.modules.agent.models import AgentJob
from app.modules.identity.models import User, UserSession
from app.modules.issue.models import Issue, IssueLink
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
    assert job_fks == {"user_id": "RESTRICT", "plan_id": "SET NULL", "authorized_by": "SET NULL"}


def test_alembic_reads_the_current_head() -> None:
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)
    assert script.get_heads() == ["0018_ai_task_authorization"]
    revision = script.get_revision("0002_sprint2_core_tables")
    assert revision is not None
    assert revision.down_revision == "0001_sprint0_base"
    current = script.get_revision("0003_information_items")
    assert current is not None
    assert current.down_revision == "0002_sprint2_core_tables"
    history = script.get_revision("0004_history_append_only")
    assert history is not None
    assert history.down_revision == "0003_information_items"
    viewing = script.get_revision("0006_viewing_records")
    assert viewing is not None
    assert viewing.down_revision == "0005_parse_status_length"
    communication = script.get_revision("0007_communication_records")
    assert communication is not None
    assert communication.down_revision == "0006_viewing_records"
    issues = script.get_revision("0008_issues")
    assert issues is not None
    assert issues.down_revision == "0007_communication_records"
    stored = script.get_revision("0009_material_stored_status")
    assert stored is not None
    assert stored.down_revision == "0008_issues"
    claims = script.get_revision("0010_extracted_claims")
    assert claims is not None
    assert claims.down_revision == "0009_material_stored_status"
    verification = script.get_revision("0011_verification")
    assert verification is not None
    assert verification.down_revision == "0010_extracted_claims"
    recheck = script.get_revision("0012_verification_recheck")
    assert recheck is not None
    assert recheck.down_revision == "0011_verification"
    contract_job = script.get_revision("0013_contract_job_unique")
    assert contract_job is not None
    assert contract_job.down_revision == "0012_verification_recheck"
    comparison = script.get_revision("0014_comparison")
    assert comparison is not None
    assert comparison.down_revision == "0013_contract_job_unique"
    idempotency = script.get_revision("0015_comparison_idempotency")
    assert idempotency is not None
    assert idempotency.down_revision == "0014_comparison"
    grants = script.get_revision("0016_role_grants")
    assert grants is not None
    assert grants.down_revision == "0015_comparison_idempotency"
    active_extract = script.get_revision("0017_extract_job_active")
    assert active_extract is not None
    assert active_extract.down_revision == "0016_role_grants"
    ai_task = script.get_revision("0018_ai_task_authorization")
    assert ai_task is not None
    assert ai_task.down_revision == "0017_extract_job_active"


def test_issue_check_constraint_names_match_the_migration() -> None:
    issue_checks = {
        constraint.name
        for constraint in Issue.__table__.constraints
        if isinstance(constraint, CheckConstraint)
    }
    link_checks = {
        constraint.name
        for constraint in IssueLink.__table__.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert issue_checks == {
        "ck_issues_status",
        "ck_issues_origin",
        "ck_issues_resolved_at",
        "ck_issues_closed_at",
    }
    assert link_checks == {"ck_issue_links_target_type"}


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


def test_stored_status_migration_adds_value_and_backfills_images() -> None:
    source = Path("alembic/versions/0009_material_stored_status.py").read_text(encoding="utf-8")
    assert 'down_revision: str | None = "0008_issues"' in source
    assert "'stored'" in source
    assert "material_type = 'image'" in source
    assert "parse_status = 'pending'" in source
    assert "ck_materials_parse_status" in source
    assert "IF EXISTS (SELECT 1 FROM materials WHERE parse_status = 'stored')" in source


def test_migration_does_not_call_create_all() -> None:
    source = Path("alembic/versions/0001_sprint0_base.py").read_text(encoding="utf-8")
    assert "create_all" not in source
    for name in ("users", "user_sessions", "rental_plans", "agent_jobs"):
        assert name in source
