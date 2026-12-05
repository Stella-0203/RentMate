"""TC-CMP-06: real rentmate_app / rentmate_migrator role privileges.

Set ``DATABASE_URL_APP`` to connect as the app role directly; otherwise the
test switches role on a superuser connection (the role still exists in the
cluster and PostgreSQL enforces its grants either way).
"""

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.pool import NullPool

from tests import _m10_support as support

_ROLES = ("rentmate_app", "rentmate_migrator")
_TABLES = (
    "comparison_plans",
    "comparison_plan_properties",
    "comparison_dimensions",
    "comparison_results",
    "comparison_summaries",
)


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _engine(url: str | None = None):
    return create_engine(url or os.environ["DATABASE_URL"], poolclass=NullPool)


def _roles_available() -> bool:
    engine = _engine()
    try:
        with engine.connect() as db:
            found = set(
                db.execute(
                    text("SELECT rolname FROM pg_roles WHERE rolname = ANY(:names)"),
                    {"names": list(_ROLES)},
                ).scalars()
            )
        return found == set(_ROLES)
    except Exception:
        return False
    finally:
        engine.dispose()


pytestmark = pytest.mark.skipif(
    not _roles_available(),
    reason="rentmate_app/rentmate_migrator roles are not installed in this PostgreSQL cluster",
)


@pytest.fixture
def seeded():
    user = support.new_user()
    support.provision_user(user)
    engine = _engine()
    try:
        with engine.begin() as db:
            plan_id = db.execute(
                text(
                    "INSERT INTO rental_plans (user_id, name) "
                    "VALUES (:uid, :name) RETURNING id"
                ),
                {"uid": user.id, "name": f"{support.PLAN_PREFIX}roles-{uuid.uuid4().hex[:6]}"},
            ).scalar_one()
            comparison_id = db.execute(
                text(
                    "INSERT INTO comparison_plans (plan_id, name, created_by) "
                    "VALUES (:pid, 'roles', :uid) RETURNING id"
                ),
                {"pid": plan_id, "uid": user.id},
            ).scalar_one()
    finally:
        engine.dispose()
    yield user, plan_id, comparison_id
    support.purge()


@contextmanager
def _as_role(role: str) -> Iterator:
    url = os.environ.get("DATABASE_URL_APP") if role == "rentmate_app" else None
    engine = _engine(url)
    connection = engine.connect()
    try:
        if url is None:
            connection.execute(text(f"SET ROLE {role}"))
            connection.commit()
        yield connection
    finally:
        try:
            connection.execute(text("RESET ROLE"))
            connection.commit()
        except Exception:
            connection.rollback()
        connection.close()
        engine.dispose()


def _sqlstate(error: ProgrammingError) -> str | None:
    return getattr(error.orig, "sqlstate", None) or getattr(error.orig, "pgcode", None)


def _insert_result(connection, comparison_id, created_by) -> str:
    result_id = connection.execute(
        text(
            """
            INSERT INTO comparison_results
              (comparison_plan_id, created_by, input_fingerprint, snapshot)
            VALUES (:cid, :uid, 'roles-fp', '{"rows": []}'::jsonb)
            RETURNING id
            """
        ),
        {"cid": comparison_id, "uid": created_by},
    ).scalar_one()
    connection.commit()
    return str(result_id)


def test_migrator_owns_all_comparison_tables():
    engine = _engine()
    try:
        with engine.connect() as db:
            owners = dict(
                db.execute(
                    text(
                        "SELECT c.relname, r.rolname FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "JOIN pg_roles r ON r.oid = c.relowner "
                        "WHERE n.nspname = 'public' AND c.relname = ANY(:tables)"
                    ),
                    {"tables": list(_TABLES)},
                ).all()
            )
        assert owners == {table: "rentmate_migrator" for table in _TABLES}
    finally:
        engine.dispose()


def test_app_role_can_use_plans_and_results_but_not_snapshot(seeded):
    user, _plan_id, comparison_id = seeded

    with _as_role("rentmate_app") as connection:
        assert connection.execute(
            text("SELECT current_user")
        ).scalar_one() == "rentmate_app"

        result_id = _insert_result(connection, comparison_id, user.id)

        connection.execute(
            text(
                "UPDATE comparison_results "
                "SET stale_at = now(), stale_reason = '需求变化' WHERE id = :rid"
            ),
            {"rid": result_id},
        )
        connection.commit()
        assert connection.execute(
            text("SELECT stale_reason FROM comparison_results WHERE id = :rid"),
            {"rid": result_id},
        ).scalar_one() == "需求变化"

        connection.execute(
            text("UPDATE comparison_plans SET name = '改名' WHERE id = :cid"),
            {"cid": comparison_id},
        )
        connection.commit()

        with pytest.raises(ProgrammingError) as snapshot_update:
            connection.execute(
                text("UPDATE comparison_results SET snapshot = '{}'::jsonb WHERE id = :rid"),
                {"rid": result_id},
            )
        assert _sqlstate(snapshot_update.value) == "42501"
        connection.rollback()

        with pytest.raises(ProgrammingError) as result_delete:
            connection.execute(
                text("DELETE FROM comparison_results WHERE id = :rid"),
                {"rid": result_id},
            )
        assert _sqlstate(result_delete.value) == "42501"
        connection.rollback()

        with pytest.raises(ProgrammingError) as fingerprint_update:
            connection.execute(
                text(
                    "UPDATE comparison_results SET input_fingerprint = 'tampered' "
                    "WHERE id = :rid"
                ),
                {"rid": result_id},
            )
        assert _sqlstate(fingerprint_update.value) == "42501"
        connection.rollback()

        summary_id = connection.execute(
            text(
                "INSERT INTO comparison_summaries (result_id, summary_text) "
                "VALUES (:rid, '摘要') RETURNING id"
            ),
            {"rid": result_id},
        ).scalar_one()
        connection.commit()
        assert connection.execute(
            text("SELECT count(*) FROM comparison_summaries WHERE id = :sid"),
            {"sid": summary_id},
        ).scalar_one() == 1

        with pytest.raises(ProgrammingError) as summary_update:
            connection.execute(
                text(
                    "UPDATE comparison_summaries SET summary_text = '改' WHERE id = :sid"
                ),
                {"sid": summary_id},
            )
        assert _sqlstate(summary_update.value) == "42501"
        connection.rollback()


def test_app_role_cannot_create_tables():
    with _as_role("rentmate_app") as connection:
        with pytest.raises(ProgrammingError) as ddl:
            connection.execute(
                text("CREATE TABLE m10_a_forbidden_table (id integer)")
            )
        assert _sqlstate(ddl.value) == "42501"
        connection.rollback()


def test_migrator_role_can_delete_comparison_results(seeded):
    user, _plan_id, comparison_id = seeded

    with _as_role("rentmate_migrator") as connection:
        assert connection.execute(
            text("SELECT current_user")
        ).scalar_one() == "rentmate_migrator"
        result_id = _insert_result(connection, comparison_id, user.id)
        connection.execute(
            text("DELETE FROM comparison_results WHERE id = :rid"),
            {"rid": result_id},
        )
        connection.commit()
        assert connection.execute(
            text("SELECT count(*) FROM comparison_results WHERE id = :rid"),
            {"rid": result_id},
        ).scalar_one() == 0
