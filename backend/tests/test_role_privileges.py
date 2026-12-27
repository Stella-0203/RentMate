"""W1-B database role and least-privilege checks.

The matrix mirrors the actual Repository/Service/Worker SQL and the approved
W1 decisions:
- comparison_dimensions / comparison_plan_properties are the only app DELETE
  exception (M10 hard-delete behavior);
- verification_items needs the Agent/disposition/archive-link columns;
- app never reads alembic_version.
"""

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

_APP = "rentmate_app"
_MIGRATOR = "rentmate_migrator"

_TABLES = (
    "users",
    "user_sessions",
    "rental_plans",
    "requirements",
    "properties",
    "materials",
    "material_links",
    "information_items",
    "source_assertions",
    "information_history",
    "difference_records",
    "difference_record_assertions",
    "communication_records",
    "communication_versions",
    "viewing_records",
    "viewing_observations",
    "issues",
    "issue_links",
    "issue_logs",
    "extracted_claims",
    "verification_tasks",
    "verification_items",
    "comparison_plans",
    "comparison_plan_properties",
    "comparison_dimensions",
    "comparison_results",
    "comparison_summaries",
    "agent_jobs",
    "ai_installations",
    "ai_binding_codes",
)
_TABLE_UPDATE = {
    "rental_plans",
    "requirements",
    "properties",
    "information_items",
    "difference_records",
    "viewing_records",
    "issues",
    "extracted_claims",
    "agent_jobs",
    "ai_installations",
    "ai_binding_codes",
}
_COLUMN_UPDATE = {
    "users": {"last_login_at", "updated_at"},
    "user_sessions": {"revoked_at", "last_seen_at"},
    "material_links": {"unlinked_at"},
    "source_assertions": {"source_status", "excerpt", "superseded_by"},
    "communication_records": {"current_version_no"},
    "verification_tasks": {"completed_at", "closed_at", "closed_reason"},
    "verification_items": {
        "found",
        "excerpt",
        "locator",
        "archive_link_status",
        "archive_item_id",
        "archive_value_snapshot",
        "text_match",
        "disposition",
        "manual_excerpt",
        "disposition_note",
        "disposed_by",
        "disposed_at",
        "updated_at",
    },
    "comparison_plans": {"name", "updated_at"},
    "comparison_results": {"stale_at", "stale_reason"},
    "materials": {
        "parse_status",
        "parse_error",
        "deleted_at",
        "content_deleted_at",
        "content_text",
        "parsed_text",
        "storage_key",
        "byte_size",
        "mime_type",
        "updated_at",
    },
}
_DELETE = {"comparison_dimensions", "comparison_plan_properties"}
_SEQUENCES = {
    "difference_record_assertions_id_seq",
    "information_history_id_seq",
    "issue_links_id_seq",
    "issue_logs_id_seq",
}


def _admin_engine():
    return create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)


def _app_connection():
    url = os.environ.get("DATABASE_URL_APP")
    engine = create_engine(url or os.environ["DATABASE_URL"], pool_pre_ping=True)
    connection = engine.connect()
    if not url:
        connection.execute(text(f"SET ROLE {_APP}"))
        connection.commit()
    return engine, connection


def _migrator_connection():
    url = os.environ["DATABASE_URL_MIGRATOR"]
    engine = create_engine(url, pool_pre_ping=True)
    return engine, engine.connect()


def _sqlstate(exc: ProgrammingError) -> str | None:
    return getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)


def test_roles_have_least_privilege_attributes_and_no_membership():
    engine = _admin_engine()
    try:
        with engine.connect() as db:
            rows = {
                row[0]: row[1:]
                for row in db.execute(
                    text(
                        "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, "
                        "rolcanlogin, rolinherit, rolreplication, rolbypassrls "
                        "FROM pg_roles WHERE rolname IN (:app, :migrator)"
                    ),
                    {"app": _APP, "migrator": _MIGRATOR},
                ).all()
            }
            for role in (_APP, _MIGRATOR):
                assert rows[role][0:1] == (False,)
                assert rows[role][1:4] == (False, False, True)  # createdb/create role/login
                assert rows[role][5] is False  # replication
                assert rows[role][6] is False  # bypassrls
            assert db.execute(
                text("SELECT pg_has_role(:app, 'rentmate', 'MEMBER')"), {"app": _APP}
            ).scalar_one() is False
            assert db.execute(
                text("SELECT pg_has_role(:migrator, 'rentmate', 'MEMBER')"),
                {"migrator": _MIGRATOR},
            ).scalar_one() is False
    finally:
        engine.dispose()


def test_schema_and_alembic_version_boundaries():
    engine = _admin_engine()
    try:
        with engine.connect() as db:
            assert db.execute(
                text("SELECT has_schema_privilege(:r, 'public', 'USAGE')"), {"r": _APP}
            ).scalar_one() is True
            assert db.execute(
                text("SELECT has_schema_privilege(:r, 'public', 'CREATE')"), {"r": _APP}
            ).scalar_one() is False
            assert db.execute(
                text("SELECT has_schema_privilege(:r, 'public', 'USAGE')"), {"r": _MIGRATOR}
            ).scalar_one() is True
            assert db.execute(
                text("SELECT has_schema_privilege(:r, 'public', 'CREATE')"), {"r": _MIGRATOR}
            ).scalar_one() is True
            assert db.execute(
                text("SELECT has_table_privilege(:r, 'alembic_version', 'SELECT')"),
                {"r": _APP},
            ).scalar_one() is False
            assert db.execute(
                text("SELECT has_table_privilege(:r, 'alembic_version', 'SELECT')"),
                {"r": _MIGRATOR},
            ).scalar_one() is True
    finally:
        engine.dispose()


def test_table_and_column_privilege_matrix():
    engine = _admin_engine()
    try:
        with engine.connect() as db:
            for table in _TABLES:
                assert db.execute(
                    text("SELECT has_table_privilege(:r, :t, 'SELECT')"),
                    {"r": _APP, "t": f"public.{table}"},
                ).scalar_one() is True, table
                assert db.execute(
                    text("SELECT has_table_privilege(:r, :t, 'INSERT')"),
                    {"r": _APP, "t": f"public.{table}"},
                ).scalar_one() is True, table
                expected_table_update = table in _TABLE_UPDATE
                assert db.execute(
                    text("SELECT has_table_privilege(:r, :t, 'UPDATE')"),
                    {"r": _APP, "t": f"public.{table}"},
                ).scalar_one() is expected_table_update, table
                expected_delete = table in _DELETE
                assert db.execute(
                    text("SELECT has_table_privilege(:r, :t, 'DELETE')"),
                    {"r": _APP, "t": f"public.{table}"},
                ).scalar_one() is expected_delete, table

            for table, columns in _COLUMN_UPDATE.items():
                for column in columns:
                    assert db.execute(
                        text(
                            "SELECT has_column_privilege(:r, :t, :c, 'UPDATE')"
                        ),
                        {"r": _APP, "t": f"public.{table}", "c": column},
                    ).scalar_one() is True, (table, column)

            # Immutable / evidence columns stay outside the app matrix.
            for table, column in (
                ("verification_items", "claim_snapshot"),
                ("verification_items", "snapshot_version"),
                ("verification_items", "item_code"),
                ("source_assertions", "content_text"),
                ("source_assertions", "material_id"),
                ("comparison_results", "snapshot"),
                ("comparison_results", "input_fingerprint"),
                ("users", "role"),
                ("users", "password_hash"),
            ):
                assert db.execute(
                    text("SELECT has_column_privilege(:r, :t, :c, 'UPDATE')"),
                    {"r": _APP, "t": f"public.{table}", "c": column},
                ).scalar_one() is False, (table, column)

            for sequence in _SEQUENCES:
                assert db.execute(
                    text("SELECT has_sequence_privilege(:r, :s, 'USAGE')"),
                    {"r": _APP, "s": f"public.{sequence}"},
                ).scalar_one() is True, sequence
    finally:
        engine.dispose()


def test_migrator_owns_public_objects_and_can_touch_alembic_version():
    engine = _admin_engine()
    try:
        with engine.connect() as db:
            assert db.execute(
                text(
                    "SELECT count(*) FROM pg_tables "
                    "WHERE schemaname='public' AND tableowner <> :owner"
                ),
                {"owner": _MIGRATOR},
            ).scalar_one() == 0
            assert db.execute(
                text(
                    "SELECT count(*) FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid=c.relnamespace "
                    "WHERE n.nspname='public' AND c.relkind='S' "
                    "AND pg_get_userbyid(c.relowner) <> :owner"
                ),
                {"owner": _MIGRATOR},
            ).scalar_one() == 0
    finally:
        engine.dispose()

    migrator_engine, connection = _migrator_connection()
    try:
        version = connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one()
        connection.execute(
            text("UPDATE alembic_version SET version_num = :v"),
            {"v": version},
        )
        connection.rollback()
    finally:
        connection.close()
        migrator_engine.dispose()


def test_app_role_can_use_required_columns_but_not_immutable_ones():
    engine, connection = _app_connection()
    try:
        assert connection.execute(text("SELECT current_user")).scalar_one() == _APP
        connection.execute(
            text(
                "UPDATE verification_items SET "
                "found=found, excerpt=excerpt, locator=locator, "
                "archive_link_status=archive_link_status, "
                "archive_value_snapshot=archive_value_snapshot, "
                "updated_at=updated_at WHERE false"
            )
        )
        connection.rollback()
        connection.execute(
            text(
                "UPDATE materials SET parse_status=parse_status, "
                "parse_error=parse_error, storage_key=storage_key, "
                "content_text=content_text, updated_at=updated_at WHERE false"
            )
        )
        connection.rollback()
        connection.execute(
            text(
                "UPDATE source_assertions SET source_status=source_status, "
                "excerpt=excerpt, superseded_by=superseded_by WHERE false"
            )
        )
        connection.rollback()

        with pytest.raises(ProgrammingError) as immutable:
            connection.execute(
                text(
                    "UPDATE verification_items SET claim_snapshot=claim_snapshot "
                    "WHERE false"
                )
            )
        assert _sqlstate(immutable.value) == "42501"
        connection.rollback()

        with pytest.raises(ProgrammingError) as delete:
            connection.execute(text("DELETE FROM users WHERE false"))
        assert _sqlstate(delete.value) == "42501"
        connection.rollback()

        # The approved M10 exception is executable.
        connection.execute(text("DELETE FROM comparison_dimensions WHERE false"))
        connection.rollback()
    finally:
        connection.close()
        engine.dispose()


def test_app_role_cannot_run_ddl_or_set_admin_role():
    engine, connection = _app_connection()
    try:
        with pytest.raises(ProgrammingError) as ddl:
            connection.execute(text("CREATE TABLE w1_role_probe (id integer)"))
        assert _sqlstate(ddl.value) == "42501"
        connection.rollback()

        with pytest.raises(ProgrammingError) as set_role:
            connection.execute(text("SET ROLE rentmate"))
        assert _sqlstate(set_role.value) in {"42501", "22023"}
        connection.rollback()

        with pytest.raises(ProgrammingError) as alter:
            connection.execute(text("ALTER TABLE users ADD COLUMN w1_probe integer"))
        assert _sqlstate(alter.value) == "42501"
        connection.rollback()
    finally:
        connection.close()
        engine.dispose()


def test_app_role_cannot_read_alembic_version():
    engine, connection = _app_connection()
    try:
        with pytest.raises(ProgrammingError) as denied:
            connection.execute(text("SELECT version_num FROM alembic_version"))
        assert _sqlstate(denied.value) == "42501"
        connection.rollback()
    finally:
        connection.close()
        engine.dispose()
