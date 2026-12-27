"""Metadata for the shared Sprint 2 and module tables. No migration/table creation."""

import os

from sqlalchemy import CHAR, BigInteger, CheckConstraint, Numeric, SmallInteger, Text, text
from sqlalchemy.dialects.postgresql import UUID

from app.db.base import Base
from app.db.checks import (
    MATERIAL_ACTIVE_CONTENT_CHECK,
    MATERIAL_LINK_TARGET_TYPES,
    MATERIAL_ORIGINS,
    MATERIAL_PARSE_STATUSES,
    MATERIAL_TOMBSTONE_CONTENT_CHECK,
    MATERIAL_TYPES,
    PROPERTY_STATUSES,
    REQUIREMENT_CONSTRAINT_TYPES,
    REQUIREMENT_DELETED_CHECK,
    REQUIREMENT_IMPORTANCE_CHECK,
    REQUIREMENT_STATUSES,
)
from app.db.models import import_all_models
from app.db.session import create_db_engine
from app.modules.archive.models import Material, MaterialLink
from app.modules.planning.models import Requirement
from app.modules.property.models import Property

import_all_models()

_SPRINT0 = {"users", "user_sessions", "rental_plans", "agent_jobs"}
_SPRINT2 = {"requirements", "properties", "materials", "material_links"}
_ITEMS = {
    "information_items",
    "source_assertions",
    "information_history",
    "difference_records",
    "difference_record_assertions",
}
_VIEWING = {"viewing_records", "viewing_observations"}
_COMMUNICATION = {"communication_records", "communication_versions"}
_ISSUES = {"issues", "issue_links", "issue_logs"}
_CLAIMS = {"extracted_claims"}
_VERIFICATION = {"verification_tasks", "verification_items"}
_COMPARISON = {
    "comparison_plans",
    "comparison_plan_properties",
    "comparison_dimensions",
    "comparison_results",
    "comparison_summaries",
}
_AI_AUTH = {"ai_installations", "ai_binding_codes"}


def test_sprint2_tables_join_the_existing_registry() -> None:
    assert set(Base.metadata.tables) == (
        _SPRINT0
        | _SPRINT2
        | _ITEMS
        | _VIEWING
        | _COMMUNICATION
        | _ISSUES
        | _CLAIMS
        | _VERIFICATION
        | _COMPARISON
        | _AI_AUTH
    )


def test_requirement_columns_match_the_design() -> None:
    table = Requirement.__table__
    assert _length(table.c.name) == 120
    assert _length(table.c.dimension) == 32
    assert isinstance(table.c.description.type, Text) and table.c.description.nullable
    assert _length(table.c.constraint_type) == 16 and not table.c.constraint_type.nullable
    assert isinstance(table.c.importance.type, SmallInteger) and table.c.importance.nullable
    assert _default(table.c.status) == "'active'"
    assert _length(table.c.item_code) == 64 and table.c.item_code.nullable
    assert _length(table.c.operator) == 8 and table.c.operator.nullable
    assert table.c.value_num.type.precision == 14 and table.c.value_num.type.scale == 4
    assert isinstance(table.c.value_num.type, Numeric) and table.c.value_num.nullable
    assert _length(table.c.unit) == 16 and table.c.unit.nullable
    assert table.c.deleted_at.nullable and table.c.created_at.type.timezone is True
    assert _default(table.c.created_at) == "now()"
    assert _default(table.c.updated_at) == "now()"
    assert _fk(table, "plan_id") == ("rental_plans", "RESTRICT")
    checks = _check_text(table)
    assert f"constraint_type IN ('hard', 'preference')" in checks
    assert REQUIREMENT_IMPORTANCE_CHECK in checks
    assert REQUIREMENT_DELETED_CHECK in checks
    assert "operator" not in checks
    assert _index_names(table) == {
        "ix_requirements_plan_id_status",
        "ix_requirements_plan_id_dimension",
    }
    assert not any(index.unique for index in table.indexes)


def test_property_columns_match_the_design() -> None:
    table = Property.__table__
    assert _length(table.c.name) == 120 and not table.c.name.nullable
    assert isinstance(table.c.source_link.type, Text) and table.c.source_link.nullable
    assert _length(table.c.source_channel) == 80 and table.c.source_channel.nullable
    assert _default(table.c.status) == "'to_learn'"
    assert isinstance(table.c.note.type, Text) and table.c.note.nullable
    assert "deleted_at" not in table.c
    assert _fk(table, "plan_id") == ("rental_plans", "RESTRICT")
    assert f"status IN ({_quoted(PROPERTY_STATUSES)})" in _check_text(table)
    created = next(index for index in table.indexes if index.name == "ix_properties_plan_id_created_at")
    assert "created_at DESC" in " ".join(str(expression) for expression in created.expressions)
    assert not any(index.unique for index in table.indexes)


def test_material_constraints_and_indexes() -> None:
    table = Material.__table__
    assert _length(table.c.title) == 200
    assert _length(table.c.material_type) == 16 and not table.c.material_type.nullable
    assert _length(table.c.origin) == 24
    assert table.c.content_text.nullable and table.c.parsed_text.nullable
    assert _length(table.c.storage_key) == 500 and table.c.storage_key.nullable
    assert _length(table.c.mime_type) == 120 and table.c.mime_type.nullable
    assert isinstance(table.c.byte_size.type, BigInteger) and table.c.byte_size.nullable
    assert isinstance(table.c.checksum_sha256.type, CHAR) and table.c.checksum_sha256.type.length == 64
    assert _length(table.c.parse_status) == 32
    assert _default(table.c.parse_status) == "'pending'"
    assert table.c.deleted_at.nullable and table.c.content_deleted_at.nullable
    assert "is_deleted" not in table.c
    assert _fk(table, "plan_id") == ("rental_plans", "RESTRICT")
    assert _fk(table, "uploaded_by") == ("users", "RESTRICT")
    checks = _check_text(table)
    assert f"material_type IN ({_quoted(MATERIAL_TYPES)})" in checks
    assert f"origin IN ({_quoted(MATERIAL_ORIGINS)})" in checks
    assert f"parse_status IN ({_quoted(MATERIAL_PARSE_STATUSES)})" in checks
    assert "stored" in MATERIAL_PARSE_STATUSES
    assert MATERIAL_ACTIVE_CONTENT_CHECK in checks
    assert MATERIAL_TOMBSTONE_CONTENT_CHECK in checks
    assert "byte_size" not in checks
    checksum = next(index for index in table.indexes if index.name == "ix_materials_checksum_sha256")
    storage = next(index for index in table.indexes if index.name == "ux_materials_storage_key")
    assert checksum.unique is False
    assert storage.unique is True
    assert "storage_key IS NOT NULL" in str(storage.dialect_options["postgresql"]["where"])


def test_material_link_target_is_not_a_foreign_key() -> None:
    table = MaterialLink.__table__
    assert table.c.target_id.nullable is False
    assert table.c.target_id.foreign_keys == set()
    assert isinstance(table.c.target_id.type, UUID)
    assert _fk(table, "material_id") == ("materials", "RESTRICT")
    assert _fk(table, "linked_by") == ("users", "RESTRICT")
    assert _default(table.c.linked_at) == "now()"
    assert table.c.unlinked_at.nullable and table.c.note.nullable
    assert f"target_type IN ({_quoted(MATERIAL_LINK_TARGET_TYPES)})" in _check_text(table)
    active = next(index for index in table.indexes if index.name == "ux_material_links_active_target")
    assert active.unique is True
    assert [column.name for column in active.columns] == ["material_id", "target_type", "target_id"]
    assert "unlinked_at IS NULL" in str(active.dialect_options["postgresql"]["where"])
    assert _index_names(table) >= {
        "ix_material_links_target",
        "ix_material_links_material_id_unlinked_at",
    }


def test_material_content_checks_reject_unknown_in_postgresql() -> None:
    engine = create_db_engine(os.environ["DATABASE_URL"])
    statement = text(
        f"""
        SELECT label,
               (({MATERIAL_ACTIVE_CONTENT_CHECK}) IS TRUE) AS active_ok,
               (({MATERIAL_ACTIVE_CONTENT_CHECK}) IS NULL) AS active_unknown,
               (({MATERIAL_TOMBSTONE_CONTENT_CHECK}) IS TRUE) AS tombstone_ok,
               (({MATERIAL_TOMBSTONE_CONTENT_CHECK}) IS NULL) AS tombstone_unknown
        FROM (
            VALUES
                ('text_only', NULL::timestamptz, 'body'::text, NULL::text, NULL::text),
                ('empty_live', NULL::timestamptz, NULL::text, NULL::text, NULL::text),
                ('storage_only', NULL::timestamptz, NULL::text, NULL::text, 'key'::text),
                ('deleted_clear', now(), NULL::text, NULL::text, NULL::text),
                ('deleted_text', now(), 'body'::text, NULL::text, NULL::text),
                ('deleted_parsed', now(), NULL::text, 'parsed'::text, NULL::text)
        ) AS sample(label, deleted_at, content_text, parsed_text, storage_key)
        """
    )
    try:
        with engine.connect() as connection:
            rows = {row.label: row for row in connection.execute(statement)}
    finally:
        engine.dispose()
    assert rows["text_only"].active_ok is True and rows["text_only"].tombstone_ok is True
    assert rows["empty_live"].active_ok is False and rows["empty_live"].tombstone_ok is True
    assert rows["storage_only"].active_ok is True and rows["storage_only"].tombstone_ok is True
    assert rows["deleted_clear"].active_ok is True and rows["deleted_clear"].tombstone_ok is True
    assert rows["deleted_text"].active_ok is True and rows["deleted_text"].tombstone_ok is False
    assert rows["deleted_parsed"].active_ok is True and rows["deleted_parsed"].tombstone_ok is False
    assert all(row.active_unknown is False and row.tombstone_unknown is False for row in rows.values())


def _length(column: object) -> int | None:
    return getattr(column.type, "length", None)  # type: ignore[attr-defined]


def _default(column: object) -> str:
    arg = column.server_default.arg  # type: ignore[attr-defined]
    return getattr(arg, "text", str(arg))


def _fk(table: object, column_name: str) -> tuple[str, str]:
    foreign_key = next(iter(table.c[column_name].foreign_keys))  # type: ignore[attr-defined]
    return foreign_key.column.table.name, foreign_key.ondelete


def _check_text(table: object) -> str:
    parts = [
        str(constraint.sqltext)
        for constraint in table.constraints  # type: ignore[attr-defined]
        if isinstance(constraint, CheckConstraint)
    ]
    return "\n".join(parts)


def _index_names(table: object) -> set[str | None]:
    return {index.name for index in table.indexes}  # type: ignore[attr-defined]


def _quoted(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def test_closed_sets_match_the_phase4_lists() -> None:
    assert REQUIREMENT_CONSTRAINT_TYPES == ("hard", "preference")
    assert REQUIREMENT_STATUSES == ("active", "shelved", "deleted")
