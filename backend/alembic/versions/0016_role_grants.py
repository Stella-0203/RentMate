"""Least-privilege grants for rentmate_app and ownership guard for migrations.

Revision ID: 0016_role_grants
Revises: 0015_comparison_idempotency
Create Date: 2026-12-06

This migration changes privileges only; it does not change tables, columns,
indexes, constraints, or business data.  Roles must exist (ops/init_roles.sql).
When run by the superuser it also transfers public object ownership to
rentmate_migrator so later migrations can run without superuser.  When run by
rentmate_migrator it requires that ownership transfer to have happened already.

The app grant matrix intentionally follows the actual Repository/Service/Worker
SQL.  In particular:
- verification_items needs the Agent/disposition/archive-link columns;
- comparison_dimensions and comparison_plan_properties need DELETE for the
  accepted CMP-04/CMP-06 hard-delete behavior;
- app never reads alembic_version.
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

revision: str = "0016_role_grants"
down_revision: str | Sequence[str] | None = "0015_comparison_idempotency"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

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
)

_TABLE_UPDATE = (
    "rental_plans",
    "requirements",
    "properties",
    "information_items",
    "difference_records",
    "viewing_records",
    "issues",
    "extracted_claims",
    "agent_jobs",
)

_COLUMN_UPDATE = {
    "users": ("last_login_at", "updated_at"),
    "user_sessions": ("revoked_at", "last_seen_at"),
    "material_links": ("unlinked_at",),
    "source_assertions": ("source_status", "excerpt", "superseded_by"),
    "communication_records": ("current_version_no",),
    "verification_tasks": ("completed_at", "closed_at", "closed_reason"),
    "verification_items": (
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
    ),
    "comparison_plans": ("name", "updated_at"),
    "comparison_results": ("stale_at", "stale_reason"),
    "materials": (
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
    ),
}

_DELETE = ("comparison_dimensions", "comparison_plan_properties")
_SEQUENCES = (
    "difference_record_assertions_id_seq",
    "information_history_id_seq",
    "issue_links_id_seq",
    "issue_logs_id_seq",
)


def _quote_ident(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _execute(statement: str) -> None:
    op.get_bind().execute(text(statement))


def _role_exists(role: str) -> bool:
    return (
        op.get_bind()
        .execute(text("SELECT 1 FROM pg_roles WHERE rolname = :name"), {"name": role})
        .first()
        is not None
    )


def _current_role() -> tuple[str, bool]:
    row = (
        op.get_bind()
        .execute(
            text(
                "SELECT current_user, rolsuper FROM pg_roles "
                "WHERE rolname = current_user"
            )
        )
        .one()
    )
    return str(row[0]), bool(row[1])


def _transfer_ownership() -> None:
    """Used only when the migration runs as superuser.

    ops/init_roles.sql performs the same transfer for the normal bootstrap.
    Keeping it here makes a superuser-run migration self-contained for test
    databases, while the migrator-run path verifies the transfer happened.
    """

    bind = op.get_bind()
    for row in bind.execute(
        text(
            """
            SELECT c.relname
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
            ORDER BY c.relname
            """
        )
    ).all():
        name = row[0]
        _execute(f"ALTER TABLE public.{_quote_ident(name)} OWNER TO {_MIGRATOR}")
    for row in bind.execute(
        text(
            """
            SELECT c.relname
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'S'
              AND NOT EXISTS (
                SELECT 1 FROM pg_depend d
                WHERE d.objid = c.oid
                  AND d.classid = 'pg_class'::regclass
                  AND d.refclassid = 'pg_class'::regclass
                  AND d.deptype IN ('a', 'i')
              )
            ORDER BY c.relname
            """
        )
    ).all():
        name = row[0]
        _execute(f"ALTER SEQUENCE public.{_quote_ident(name)} OWNER TO {_MIGRATOR}")


def _verify_migrator_owns_public_objects() -> None:
    bind = op.get_bind()
    missing_tables = bind.execute(
        text(
            """
            SELECT tablename
            FROM pg_tables
            WHERE schemaname = 'public' AND tableowner <> :owner
            ORDER BY tablename
            """
        ),
        {"owner": _MIGRATOR},
    ).scalars().all()
    missing_sequences = bind.execute(
        text(
            """
            SELECT c.relname
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'S'
              AND pg_get_userbyid(c.relowner) <> :owner
            ORDER BY c.relname
            """
        ),
        {"owner": _MIGRATOR},
    ).scalars().all()
    if missing_tables or missing_sequences:
        raise RuntimeError(
            "0016_role_grants must run after ops/init_roles.sql: "
            f"objects not owned by {_MIGRATOR}: "
            f"tables={list(missing_tables)}, sequences={list(missing_sequences)}"
        )


def _revoke_app_privileges() -> None:
    _execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {_APP}")
    _execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {_APP}")


def _grant_app_privileges() -> None:
    tables = ", ".join(_TABLES)
    _execute(f"GRANT SELECT, INSERT ON TABLE {tables} TO {_APP}")
    _execute(
        f"GRANT UPDATE ON TABLE {', '.join(_TABLE_UPDATE)} TO {_APP}"
    )
    for table, columns in _COLUMN_UPDATE.items():
        cols = ", ".join(columns)
        _execute(f"GRANT UPDATE ({cols}) ON TABLE {table} TO {_APP}")
    _execute(
        f"GRANT DELETE ON TABLE {', '.join(_DELETE)} TO {_APP}"
    )
    _execute(
        f"GRANT USAGE ON SEQUENCE {', '.join(_SEQUENCES)} TO {_APP}"
    )
    # Migration metadata is never exposed to the runtime role.
    _execute(f"REVOKE ALL ON TABLE alembic_version FROM {_APP}")


def _set_default_privileges() -> None:
    _execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {_MIGRATOR} IN SCHEMA public "
        f"REVOKE ALL ON TABLES FROM {_APP}"
    )
    _execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {_MIGRATOR} IN SCHEMA public "
        f"REVOKE ALL ON SEQUENCES FROM {_APP}"
    )
    _execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {_MIGRATOR} IN SCHEMA public "
        f"GRANT SELECT, INSERT ON TABLES TO {_APP}"
    )
    _execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {_MIGRATOR} IN SCHEMA public "
        f"GRANT USAGE ON SEQUENCES TO {_APP}"
    )


def upgrade() -> None:
    if not _role_exists(_APP) or not _role_exists(_MIGRATOR):
        raise RuntimeError(
            "0016_role_grants requires rentmate_app and rentmate_migrator; "
            "run ops/init_roles.sql first"
        )

    current_role, is_superuser = _current_role()
    if is_superuser:
        # Schema grants normally come from ops/init_roles.sql; repeat them so a
        # superuser-run test database has the same shape.
        _execute(f"GRANT USAGE ON SCHEMA public TO {_APP}")
        _execute(f"GRANT USAGE, CREATE ON SCHEMA public TO {_MIGRATOR}")
        db_name = op.get_bind().execute(text("SELECT current_database()")).scalar_one()
        _execute(
            f"GRANT CONNECT ON DATABASE {_quote_ident(str(db_name))} "
            f"TO {_APP}, {_MIGRATOR}"
        )
        _transfer_ownership()
    elif current_role != _MIGRATOR:
        raise RuntimeError(
            "0016_role_grants must run as rentmate_migrator or a superuser; "
            f"current role is {current_role}"
        )
    else:
        _verify_migrator_owns_public_objects()

    _revoke_app_privileges()
    _grant_app_privileges()
    _set_default_privileges()


def downgrade() -> None:
    # Ownership transfer is a one-time bootstrap action and is deliberately not
    # reversed here: restoring superuser ownership would weaken the boundary.
    _revoke_app_privileges()
    _execute(f"REVOKE ALL ON TABLE alembic_version FROM {_APP}")
    _execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {_MIGRATOR} IN SCHEMA public "
        f"REVOKE ALL ON TABLES FROM {_APP}"
    )
    _execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {_MIGRATOR} IN SCHEMA public "
        f"REVOKE ALL ON SEQUENCES FROM {_APP}"
    )
