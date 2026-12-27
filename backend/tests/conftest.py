"""Test defaults. Schema is never created with metadata.create_all().

Defaults point at the dedicated test database (rentmate_test), never at the
development database. A session guard verifies the URL and server-side
current_database() before any test; explicit dev/E2E/other targets fail closed.
Database-backed tests declare the minimum Alembic revision they need; M06/M04
communication tests need 0007, M09/default needs 0008. Rebuild the test DB to
the current head before running DB tests.
"""

import os
from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

os.environ.setdefault("ALLOWED_ORIGINS", "http://testserver")
os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate_test",
)
os.environ.setdefault(
    "DATABASE_URL_MIGRATOR",
    "postgresql+psycopg://rentmate_migrator:change-me@127.0.0.1:5432/rentmate_test",
)
os.environ.setdefault(
    "DATABASE_URL_APP",
    "postgresql+psycopg://rentmate_app:change-me@127.0.0.1:5432/rentmate_test",
)

TEST_DATABASE_NAME = "rentmate_test"


def verify_test_database(url: str) -> str:
    """Fail closed unless ``url`` targets the dedicated test database.

    The URL's database name is checked before connecting so an accidental
    development/E2E target is never touched. The server-side
    ``current_database()`` is checked after connecting so URL rewriting /
    proxies cannot silently redirect the tests.
    """

    try:
        parsed = make_url(url)
    except Exception as exc:
        raise pytest.UsageError("DATABASE_URL is not a valid database URL") from exc
    if parsed.get_backend_name() != "postgresql":
        raise pytest.UsageError("DATABASE_URL must use PostgreSQL")
    if parsed.database != TEST_DATABASE_NAME:
        shown = parsed.render_as_string(hide_password=True)
        raise pytest.UsageError(
            f"DATABASE_URL must target the dedicated test database "
            f"{TEST_DATABASE_NAME!r}; got {parsed.database!r} ({shown})"
        )

    engine = create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 3})
    try:
        with engine.connect() as connection:
            actual = connection.execute(text("SELECT current_database()")).scalar_one()
    except Exception as exc:
        raise pytest.UsageError(
            "cannot verify DATABASE_URL target; tests refuse to run without "
            f"a reachable {TEST_DATABASE_NAME!r} database"
        ) from exc
    finally:
        engine.dispose()
    if actual != TEST_DATABASE_NAME:
        raise pytest.UsageError(
            f"DATABASE_URL resolved to {actual!r}, expected {TEST_DATABASE_NAME!r}"
        )
    return actual


_REVISION_ORDER = (
    "0001_sprint0_base",
    "0002_sprint2_core_tables",
    "0003_information_items",
    "0004_history_append_only",
    "0005_parse_status_length",
    "0006_viewing_records",
    "0007_communication_records",
    "0008_issues",
    "0009_material_stored_status",
    "0010_extracted_claims",
    "0011_verification",
    "0012_verification_recheck",
    "0013_contract_job_unique",
    "0014_comparison",
    "0015_comparison_idempotency",
    "0016_role_grants",
    "0017_extract_job_active",
    "0018_ai_task_authorization",
)
_DEFAULT_DB_REVISION = "0018_ai_task_authorization"
_DB_TEST_MODULES = frozenset(
    {
        "test_agent_execution.py",
        "test_agent_jobs.py",
        "test_ai_authorization.py",
        "test_admin_api.py",
        "test_archive_claim.py",
        "test_archive_files.py",
        "test_claim_dispose.py",
        "test_claim_dispose_auth_api.py",
        "test_claim_available.py",
        "test_auth.py",
        "test_communication_api.py",
        "test_communication_material_links.py",
        "test_communication_queries.py",
        "test_communication_transactions.py",
        "test_comparison_api.py",
        "test_comparison_generate.py",
        "test_comparison_idempotency.py",
        "test_comparison_migration.py",
        "test_comparison_results.py",
        "test_comparison_service.py",
        "test_comparison_stale.py",
        "test_differences.py",
        "test_extract_commitments_handler.py",
        "test_extract_contract_items_handler.py",
        "test_extract_material_handler.py",
        "test_extraction_migration.py",
        "test_history_append_only.py",
        "test_information_items.py",
        "test_material_candidates.py",
        "test_material_claims_api.py",
        "test_material_link_targets.py",
        "test_materials.py",
        "test_organize_observation_handler.py",
        "test_planning_api.py",
        "test_planning_property_auth.py",
        "test_planning_queries.py",
        "test_planning_transactions.py",
        "test_property_api.py",
        "test_property_transactions.py",
        "test_read_context.py",
        "test_recheck.py",
        "test_viewing_api.py",
        "test_viewing_checklist.py",
        "test_viewing_migration.py",
        "test_viewing_observations.py",
        "test_viewing_organize.py",
        "test_viewing_service.py",
        "test_verification_data.py",
        "test_verification_migration.py",
        "test_verification_create_service.py",
        "test_verification_read_service.py",
        "test_verification_state_service.py",
        "test_verification_api.py",
        "test_verification_recheck.py",
        "test_verification_recheck_concurrency.py",
        "test_verification_worker.py",
        "test_verification_agent.py",
        # M09 DB tests require 0008 (default minimum below).
        "test_issue_api.py",
        "test_issue_integration.py",
        "test_issue_migration.py",
        "test_issue_transactions.py",
        "test_m10_a_roles.py",
    }
)
# Minimum schema revision each module actually needs. M06/M04 communication
# tests can run at 0007; the default (and M09/M04 image tests) requires 0009 or
# newer; M07 claim tests require 0010.
_DB_TEST_MIN_REVISION = {
    "test_communication_api.py": "0007_communication_records",
    "test_communication_material_links.py": "0007_communication_records",
    "test_communication_queries.py": "0007_communication_records",
    "test_communication_transactions.py": "0007_communication_records",
    "test_materials.py": "0009_material_stored_status",
    "test_archive_claim.py": "0010_extracted_claims",
    "test_claim_dispose.py": "0010_extracted_claims",
    "test_claim_dispose_auth_api.py": "0010_extracted_claims",
    "test_extraction_migration.py": "0010_extracted_claims",
    "test_verification_data.py": "0012_verification_recheck",
    "test_verification_migration.py": "0012_verification_recheck",
    "test_verification_create_service.py": "0012_verification_recheck",
    "test_verification_read_service.py": "0012_verification_recheck",
    "test_verification_state_service.py": "0012_verification_recheck",
    "test_verification_api.py": "0012_verification_recheck",
    "test_verification_recheck.py": "0013_contract_job_unique",
    "test_verification_recheck_concurrency.py": "0013_contract_job_unique",
    "test_verification_worker.py": "0013_contract_job_unique",
    "test_verification_agent.py": "0012_verification_recheck",
}
_DB_TEST_NODE_NAMES = frozenset(
    {("test_sprint2_models.py", "test_material_content_checks_reject_unknown_in_postgresql")}
)
_revision_cache: str | None = None
_revision_error: str | None = None


def _database_revision() -> str | None:
    global _revision_cache, _revision_error
    if _revision_cache is not None or _revision_error is not None:
        return _revision_cache
    engine = create_engine(
        os.environ["DATABASE_URL"],
        pool_pre_ping=True,
        connect_args={"connect_timeout": 3},
    )
    try:
        with engine.connect() as connection:
            _revision_cache = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
    except Exception as exc:  # pragma: no cover - exercised only on DB failure
        _revision_error = f"{type(exc).__name__}: {exc}"
    finally:
        engine.dispose()
    return _revision_cache


def _needs_database(item: pytest.Item) -> bool:
    return item.path.name in _DB_TEST_MODULES or (
        item.path.name,
        item.name,
    ) in _DB_TEST_NODE_NAMES


def _required_revision(item: pytest.Item) -> str:
    return _DB_TEST_MIN_REVISION.get(item.path.name, _DEFAULT_DB_REVISION)


def _revision_is_sufficient(current: str | None, required: str) -> bool:
    if current not in _REVISION_ORDER or required not in _REVISION_ORDER:
        return False
    return _REVISION_ORDER.index(current) >= _REVISION_ORDER.index(required)


def _skip_message(current: str | None, required: str) -> str:
    state = current if current is not None else f"unavailable ({_revision_error})"
    return (
        f"database-backed test skipped: current alembic revision={state!r}, "
        f"required>={required!r}. Rebuild rentmate_test with "
        "`alembic upgrade head` from a fresh database, or point DATABASE_URL "
        f"at a database at {required} or newer."
    )


def pytest_runtest_setup(item: pytest.Item) -> None:
    if not _needs_database(item):
        return
    # Verify the test database only when a database-backed test is actually
    # selected. Pure unit tests must run without PostgreSQL, while database
    # tests remain fail-closed: an unreachable or wrong target is a failure,
    # never a skip.
    try:
        verify_test_database(os.environ["DATABASE_URL"])
    except pytest.UsageError as exc:
        pytest.fail(str(exc), pytrace=False)
    required = _required_revision(item)
    current = _database_revision()
    if not _revision_is_sufficient(current, required):
        pytest.skip(_skip_message(current, required))


@pytest.fixture(autouse=True)
def _isolate_job_handlers() -> Iterator[None]:
    """Drop handler registrations left by another test in this process."""

    from app.modules.agent.jobs import clear_handlers

    clear_handlers()
    yield
    clear_handlers()
