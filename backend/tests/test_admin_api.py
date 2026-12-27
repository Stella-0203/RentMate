"""M12 admin API and bootstrap-script tests.

The test database is rentmate_test; helpers purge only this module's
@m12-test.example.com users and their plans/jobs after each test.
"""

import io
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.settings import Settings
from app.main import create_app
from app.modules.admin import repo, service
from app.modules.agent.admin_queries import list_admin_jobs
from app.modules.agent.models import AgentJob
from app.modules.archive.models import Material
from app.modules.identity.api import get_current_user
from app.modules.identity.models import User
from app.modules.identity.passwords import hash_password
from app.modules.identity.schemas import CurrentUser
from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property
from scripts.create_admin import main as create_admin_main

EMAIL_SUFFIX = "@m12-test.example.com"
PASSWORD = "AdminPass123"


def _engine():
    return create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)


def _verify_test_database() -> None:
    engine = _engine()
    try:
        with engine.connect() as db:
            name = db.execute(text("SELECT current_database()")).scalar_one()
            version = db.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    finally:
        engine.dispose()
    if name != "rentmate_test":
        pytest.skip(f"M12 tests must run on rentmate_test, got {name}")
    if version not in {"0013_contract_job_unique", "0014_comparison", "0015_comparison_idempotency", "0016_role_grants", "0017_extract_job_active", "0018_ai_task_authorization"}:
        pytest.skip(f"M12 tests require 0013_contract_job_unique or newer, got {version}")


@pytest.fixture(scope="module", autouse=True)
def _tables() -> None:
    _verify_test_database()


@pytest.fixture(autouse=True)
def _cleanup() -> Iterator[None]:
    _purge()
    yield
    _purge()


def _purge() -> None:
    engine = _engine()
    try:
        with engine.begin() as db:
            db.execute(
                text(
                    "DELETE FROM agent_jobs WHERE user_id IN "
                    "(SELECT id FROM users WHERE email LIKE :pattern)"
                ),
                {"pattern": f"%{EMAIL_SUFFIX}"},
            )
            db.execute(
                text(
                    "DELETE FROM materials WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE user_id IN "
                    "(SELECT id FROM users WHERE email LIKE :pattern))"
                ),
                {"pattern": f"%{EMAIL_SUFFIX}"},
            )
            db.execute(
                text(
                    "DELETE FROM properties WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE user_id IN "
                    "(SELECT id FROM users WHERE email LIKE :pattern))"
                ),
                {"pattern": f"%{EMAIL_SUFFIX}"},
            )
            db.execute(
                text(
                    "DELETE FROM requirements WHERE plan_id IN "
                    "(SELECT id FROM rental_plans WHERE user_id IN "
                    "(SELECT id FROM users WHERE email LIKE :pattern))"
                ),
                {"pattern": f"%{EMAIL_SUFFIX}"},
            )
            db.execute(
                text(
                    "DELETE FROM rental_plans WHERE user_id IN "
                    "(SELECT id FROM users WHERE email LIKE :pattern)"
                ),
                {"pattern": f"%{EMAIL_SUFFIX}"},
            )
            db.execute(
                text("DELETE FROM users WHERE email LIKE :pattern"),
                {"pattern": f"%{EMAIL_SUFFIX}"},
            )
    finally:
        engine.dispose()


def _new_user(role: str = "admin") -> CurrentUser:
    return CurrentUser(
        id=uuid.uuid4(),
        email=f"m12-{uuid.uuid4()}{EMAIL_SUFFIX}",
        display_name="M12 Admin",
        role=role,
        created_at=datetime.now(timezone.utc),
    )


def _provision_user(user: CurrentUser, *, status: str = "active") -> None:
    engine = _engine()
    try:
        with engine.begin() as db:
            db.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, display_name, role, status) "
                    "VALUES (:id, :email, :hash, :name, :role, :status)"
                ),
                {
                    "id": user.id,
                    "email": user.email,
                    "hash": hash_password(PASSWORD),
                    "name": user.display_name,
                    "role": user.role,
                    "status": status,
                },
            )
    finally:
        engine.dispose()


def _user_role_status(email: str) -> tuple[str, str]:
    engine = _engine()
    try:
        with engine.connect() as db:
            row = db.execute(
                text("SELECT role, status FROM users WHERE email=:email"),
                {"email": email},
            ).one()
            return row.role, row.status
    finally:
        engine.dispose()


def _session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=_engine(), autoflush=False, expire_on_commit=False)


@contextmanager
def _api_client(tmp_path: Path, user: CurrentUser | None) -> Iterator[TestClient]:
    settings = Settings(
        _env_file=None,
        database_url=os.environ["DATABASE_URL"],
        storage_dir=str(tmp_path / "uploads"),
        llm_enabled=False,
        allow_register=True,
        cookie_secure=False,
        session_absolute_ttl_seconds=None,
        session_idle_ttl_seconds=None,
    )
    application = create_app(settings)
    if user is not None:
        async def fake_current_user() -> CurrentUser:
            return user

        application.dependency_overrides[get_current_user] = fake_current_user
    with TestClient(application, headers={"Origin": "http://testserver"}) as client:
        yield client


def _seed(user: CurrentUser) -> dict[str, object]:
    _provision_user(user)
    base = datetime.now(timezone.utc).replace(microsecond=0)
    factory = _session_factory()
    try:
        with factory() as db:
            plan = RentalPlan(user_id=user.id, name="m12-plan")
            db.add(plan)
            db.flush()
            prop = Property(plan_id=plan.id, name="m12-property")
            db.add(prop)
            db.flush()

            pending = Material(
                plan_id=plan.id,
                title="pending",
                material_type="text",
                origin="upload",
                content_text="pending text",
                parse_status="pending",
                uploaded_by=user.id,
            )
            stored = Material(
                plan_id=plan.id,
                title="stored",
                material_type="image",
                origin="upload",
                storage_key="m12-secret-storage-key",
                mime_type="image/png",
                parse_status="stored",
                uploaded_by=user.id,
            )
            parse_failed = Material(
                plan_id=plan.id,
                title="parse-failed",
                material_type="text",
                origin="upload",
                content_text="bad text",
                parse_status="parse_failed",
                parse_error="SECRET PARSE ERROR",
                uploaded_by=user.id,
            )
            extraction_failed = Material(
                plan_id=plan.id,
                title="extraction-failed",
                material_type="pdf",
                origin="upload",
                content_text="bad pdf",
                parse_status="extraction_failed",
                uploaded_by=user.id,
            )
            deleted = Material(
                plan_id=plan.id,
                title="deleted",
                material_type="text",
                origin="upload",
                deleted_at=base,
                content_deleted_at=base,
                parse_status="pending",
                uploaded_by=user.id,
            )
            db.add_all([pending, stored, parse_failed, extraction_failed, deleted])
            db.flush()

            jobs: dict[str, uuid.UUID] = {}

            def add_job(
                key: str,
                *,
                status: str,
                task_type: str = "extract_material",
                target_type: str = "material",
                target_id: uuid.UUID | None = None,
                attempt: int = 1,
                max_attempts: int = 3,
                error_code: str | None = None,
                last_error: str | None = None,
                result_json: dict[str, object] | None = None,
                worker_id: str | None = None,
                lease_expires_at: datetime | None = None,
                finished_at: datetime | None = None,
            ) -> None:
                job_id = uuid.uuid4()
                jobs[key] = job_id
                db.add(
                    AgentJob(
                        id=job_id,
                        user_id=user.id,
                        task_type=task_type,
                        target_type=target_type,
                        target_id=target_id or pending.id,
                        status=status,
                        attempt=attempt,
                        max_attempts=max_attempts,
                        worker_id=worker_id,
                        lease_expires_at=lease_expires_at,
                        error_code=error_code,
                        last_error=last_error,
                        payload={"storage_key": "m12-secret-payload"},
                        result_json=result_json,
                        enqueue_key=f"m12-{uuid.uuid4()}",
                        started_at=base if status != "queued" else None,
                        finished_at=finished_at,
                        created_at=base,
                    )
                )

            # W3-A D-W3-1: queued/running extract jobs on the same material
            # are intentionally forbidden; use distinct targets for the admin
            # status-count fixture.
            add_job("queued", status="queued", attempt=0, target_id=uuid.uuid4())
            add_job(
                "running",
                status="running",
                target_id=uuid.uuid4(),
                worker_id="m12-worker",
                lease_expires_at=base + timedelta(minutes=5),
            )
            add_job(
                "succeeded",
                status="succeeded",
                result_json={"excerpt": "SECRET RESULT"},
                finished_at=base,
            )
            add_job(
                "failed",
                status="failed",
                task_type="extract_contract_items",
                target_type="verification_task",
                target_id=uuid.uuid4(),
                attempt=3,
                max_attempts=3,
                error_code="schema",
                last_error="SECRET STACK raw model response",
                result_json={"excerpt": "SECRET RESULT"},
                finished_at=base,
            )
            add_job(
                "failed_unknown",
                status="failed",
                error_code="mystery_code",
                last_error="SECRET UNKNOWN",
                finished_at=base,
            )
            add_job(
                "needs_manual",
                status="needs_manual",
                task_type="cleanup_material_file",
                target_type="material",
                target_id=pending.id,
                attempt=3,
                max_attempts=3,
                error_code="handler_error",
                last_error="SECRET CLEANUP",
                finished_at=base,
            )
            add_job(
                "cancelled",
                status="cancelled",
                error_code="target_invalid",
                last_error="SECRET CANCEL",
                finished_at=base,
            )
            for index in range(3):
                add_job(
                    f"stable_{index}",
                    status="succeeded",
                    task_type="suggest_issues",
                    target_type="property",
                    target_id=prop.id,
                    finished_at=base,
                )
            db.commit()
            return {
                "plan_id": plan.id,
                "property_id": prop.id,
                "material_pending_id": pending.id,
                "jobs": jobs,
                "base": base,
            }
    finally:
        factory.kw["bind"].dispose()


def _admin_overview_counts() -> dict[str, int]:
    engine = _engine()
    try:
        with engine.connect() as db:
            return {
                "plans": int(db.execute(text("SELECT count(*) FROM rental_plans")).scalar_one()),
                "properties": int(db.execute(text("SELECT count(*) FROM properties")).scalar_one()),
                "pending": int(
                    db.execute(
                        text(
                            "SELECT count(*) FROM materials WHERE deleted_at IS NULL "
                            "AND parse_status = 'pending'"
                        )
                    ).scalar_one()
                ),
                "failed_materials": int(
                    db.execute(
                        text(
                            "SELECT count(*) FROM materials WHERE deleted_at IS NULL "
                            "AND parse_status IN ('parse_failed','extraction_failed')"
                        )
                    ).scalar_one()
                ),
                "queued": int(
                    db.execute(text("SELECT count(*) FROM agent_jobs WHERE status='queued'")).scalar_one()
                ),
                "running": int(
                    db.execute(text("SELECT count(*) FROM agent_jobs WHERE status='running'")).scalar_one()
                ),
                "failed_jobs": int(
                    db.execute(text("SELECT count(*) FROM agent_jobs WHERE status='failed'")).scalar_one()
                ),
                "needs_manual": int(
                    db.execute(
                        text("SELECT count(*) FROM agent_jobs WHERE status='needs_manual'")
                    ).scalar_one()
                ),
            }
    finally:
        engine.dispose()


def test_admin_overview_requires_admin(tmp_path: Path) -> None:
    user = _new_user("user")
    _provision_user(user)
    with _api_client(tmp_path, user) as client:
        assert client.get("/api/v1/admin/overview").status_code == 404
        assert client.get("/api/v1/admin/jobs").status_code == 404


def test_admin_endpoints_require_login(tmp_path: Path) -> None:
    with _api_client(tmp_path, None) as client:
        overview = client.get("/api/v1/admin/overview")
        jobs = client.get("/api/v1/admin/jobs")
        assert overview.status_code == 401
        assert jobs.status_code == 401
        assert overview.json()["code"] == "AUTH_REQUIRED"


def test_admin_job_page_count_and_items_are_independent_reads() -> None:
    row = SimpleNamespace(
        id=uuid.uuid4(),
        task_type="extract_material",
        status="queued",
        target_type="material",
        target_id=uuid.uuid4(),
        attempt=0,
        max_attempts=3,
        error_code=None,
        created_at=datetime.now(timezone.utc),
        started_at=None,
        finished_at=None,
    )

    class _Session:
        def __init__(self) -> None:
            self.scalar_calls = 0
            self.scalars_calls = 0

        def scalar(self, _statement):
            self.scalar_calls += 1
            return 3

        def scalars(self, _statement):
            self.scalars_calls += 1
            return SimpleNamespace(all=lambda: [row])

    session = _Session()
    page = list_admin_jobs(session, page=1, size=20)
    assert session.scalar_calls == 1
    assert session.scalars_calls == 1
    assert page.total == 3
    assert len(page.items) == 1


def test_admin_overview_counts(tmp_path: Path) -> None:
    user = _new_user()
    _seed(user)
    expected = _admin_overview_counts()
    with _api_client(tmp_path, user) as client:
        response = client.get("/api/v1/admin/overview")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["plans"] == expected["plans"]
    assert body["properties"] == expected["properties"]
    assert body["materials"] == {
        "pending": expected["pending"],
        "failed": expected["failed_materials"],
    }
    assert body["jobs"] == {
        "queued": expected["queued"],
        "running": expected["running"],
        "failed": expected["failed_jobs"],
        "needs_manual": expected["needs_manual"],
    }
    assert set(body) == {"plans", "properties", "materials", "jobs"}


def test_admin_overview_failure_is_500(monkeypatch, tmp_path: Path) -> None:
    user = _new_user()
    _seed(user)

    def boom(_db):
        raise RuntimeError("count failed")

    monkeypatch.setattr(repo, "count_plans", boom)
    with _api_client(tmp_path, user) as client:
        response = client.get("/api/v1/admin/overview")
    assert response.status_code == 500
    assert response.json()["code"] == "INTERNAL_ERROR"


def test_admin_overview_zero_counts(monkeypatch) -> None:
    user = _new_user()
    monkeypatch.setattr(repo, "count_plans", lambda _db: 0)
    monkeypatch.setattr(repo, "count_properties", lambda _db: 0)
    monkeypatch.setattr(repo, "material_health", lambda _db: repo.MaterialHealth(0, 0))
    monkeypatch.setattr(service, "count_admin_jobs_by_status", lambda _db: {
        "queued": 0,
        "running": 0,
        "succeeded": 0,
        "failed": 0,
        "needs_manual": 0,
        "cancelled": 0,
    })
    body = service.overview(None, user)
    assert body.model_dump() == {
        "plans": 0,
        "properties": 0,
        "materials": {"pending": 0, "failed": 0},
        "jobs": {"queued": 0, "running": 0, "failed": 0, "needs_manual": 0},
    }


def test_admin_jobs_filters_and_pagination(tmp_path: Path) -> None:
    user = _new_user()
    seeded = _seed(user)
    with _api_client(tmp_path, user) as client:
        response = client.get("/api/v1/admin/jobs", params={"status": "failed"})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["page"] == 1 and body["size"] == 20
        assert body["total"] == 2
        assert {item["status"] for item in body["items"]} == {"failed"}

        typed = client.get(
            "/api/v1/admin/jobs",
            params={"task_type": "extract_contract_items"},
        )
        assert typed.status_code == 200
        assert typed.json()["total"] == 1
        assert typed.json()["items"][0]["id"] == str(seeded["jobs"]["failed"])

        combined = client.get(
            "/api/v1/admin/jobs",
            params={"status": "failed", "task_type": "extract_material"},
        )
        assert combined.status_code == 200
        assert combined.json()["total"] == 1
        assert combined.json()["items"][0]["id"] == str(seeded["jobs"]["failed_unknown"])

        for params in (
            {"status": "bogus"},
            {"task_type": "bogus"},
            {"page": 0},
            {"size": 0},
            {"size": 101},
        ):
            bad = client.get("/api/v1/admin/jobs", params=params)
            assert bad.status_code == 422, (params, bad.text)
            assert bad.json()["code"] == "VALIDATION_FAILED"


def test_admin_jobs_stable_pagination(tmp_path: Path) -> None:
    user = _new_user()
    seeded = _seed(user)
    with _api_client(tmp_path, user) as client:
        first = client.get(
            "/api/v1/admin/jobs",
            params={"task_type": "suggest_issues", "page": 1, "size": 2},
        )
        second = client.get(
            "/api/v1/admin/jobs",
            params={"task_type": "suggest_issues", "page": 2, "size": 2},
        )
    assert first.status_code == 200 and second.status_code == 200
    first_ids = [item["id"] for item in first.json()["items"]]
    second_ids = [item["id"] for item in second.json()["items"]]
    expected_ids = {
        str(seeded["jobs"]["stable_0"]),
        str(seeded["jobs"]["stable_1"]),
        str(seeded["jobs"]["stable_2"]),
    }
    assert set(first_ids).isdisjoint(second_ids)
    assert set(first_ids) | set(second_ids) == expected_ids
    assert first.json()["total"] == 3


def test_admin_jobs_safe_fields_and_error_summary(tmp_path: Path) -> None:
    user = _new_user()
    seeded = _seed(user)
    with _api_client(tmp_path, user) as client:
        response = client.get("/api/v1/admin/jobs", params={"size": 100})
        assert response.status_code == 200, response.text
        text_body = response.text
    assert "payload" not in text_body
    assert "result_json" not in text_body
    assert "result_summary" not in text_body
    assert "last_error" not in text_body
    assert "SECRET" not in text_body
    assert "user_id" not in text_body
    assert "user_ref" not in text_body
    allowed = {
        "id", "task_type", "status", "target_type", "target_id",
        "attempt", "max_attempts", "error_code", "error_summary",
        "queued_at", "started_at", "finished_at",
    }
    for item in response.json()["items"]:
        assert set(item) == allowed
    by_id = {item["id"]: item for item in response.json()["items"]}
    assert by_id[str(seeded["jobs"]["failed"])]["error_summary"] == "模型输出格式无效"
    assert by_id[str(seeded["jobs"]["failed_unknown"])]["error_summary"] == "任务失败"
    assert by_id[str(seeded["jobs"]["queued"])]["error_summary"] is None
    assert by_id[str(seeded["jobs"]["running"])]["status"] == "running"


def test_admin_endpoints_real_cookie_session(tmp_path: Path) -> None:
    admin = _new_user("admin")
    normal = _new_user("user")
    _provision_user(admin)
    _provision_user(normal)

    with _api_client(tmp_path, None) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"email": admin.email, "password": PASSWORD},
        )
        assert login.status_code == 200, login.text
        assert client.get("/api/v1/admin/overview").status_code == 200
        assert client.get("/api/v1/admin/jobs").status_code == 200

    with _api_client(tmp_path, None) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"email": normal.email, "password": PASSWORD},
        )
        assert login.status_code == 200, login.text
        assert client.get("/api/v1/admin/overview").status_code == 404
        assert client.get("/api/v1/admin/jobs").status_code == 404


def test_admin_jobs_no_detail_or_actions(tmp_path: Path) -> None:
    user = _new_user()
    seeded = _seed(user)
    with _api_client(tmp_path, user) as client:
        detail = client.get(f"/api/v1/admin/jobs/{seeded['jobs']['failed']}")
        assert detail.status_code == 404
        assert client.get("/api/v1/admin/jobs/anything").status_code == 404


def test_admin_script_create_promote_and_refuse(capsys) -> None:
    email = f"m12-script-{uuid.uuid4()}{EMAIL_SUFFIX}"
    stdin = io.StringIO(f"{PASSWORD}\n")
    import sys

    old_stdin = sys.stdin
    sys.stdin = stdin
    try:
        assert create_admin_main(
            ["--email", email, "--display-name", "Script Admin", "--password-stdin"]
        ) == 0
    finally:
        sys.stdin = old_stdin
    out = capsys.readouterr()
    assert "created" in out.out
    assert PASSWORD not in out.out
    assert PASSWORD not in out.err

    engine = _engine()
    try:
        with engine.connect() as db:
            row = db.execute(
                text("SELECT role, status FROM users WHERE email=:email"),
                {"email": email},
            ).one()
            assert row.role == "admin" and row.status == "active"
    finally:
        engine.dispose()

    # Existing user promotion requires the explicit flag.
    user = _new_user("user")
    _provision_user(user)
    assert create_admin_main(
        ["--email", user.email, "--display-name", user.display_name]
    ) == 2
    engine = _engine()
    try:
        with engine.connect() as db:
            role = db.execute(
                text("SELECT role FROM users WHERE id=:id"), {"id": user.id}
            ).scalar_one()
            assert role == "user"
    finally:
        engine.dispose()
    assert create_admin_main(
        [
            "--email", user.email,
            "--display-name", user.display_name,
            "--promote-existing",
        ]
    ) == 0
    engine = _engine()
    try:
        with engine.connect() as db:
            role = db.execute(
                text("SELECT role FROM users WHERE id=:id"), {"id": user.id}
            ).scalar_one()
            assert role == "admin"
    finally:
        engine.dispose()


def test_admin_script_existing_admin_and_disabled_status(capsys) -> None:
    active_admin = _new_user("admin")
    disabled_admin = _new_user("admin")
    disabled_user = _new_user("user")
    _provision_user(active_admin)
    _provision_user(disabled_admin, status="disabled")
    _provision_user(disabled_user, status="disabled")

    assert create_admin_main(
        ["--email", active_admin.email, "--display-name", active_admin.display_name]
    ) == 0
    out = capsys.readouterr()
    assert "already_admin" in out.out
    assert PASSWORD not in out.out and PASSWORD not in out.err
    assert _user_role_status(active_admin.email) == ("admin", "active")

    assert create_admin_main(
        ["--email", disabled_admin.email, "--display-name", disabled_admin.display_name]
    ) == 2
    out = capsys.readouterr()
    assert "already_admin" not in out.out
    assert "refused: existing user is not active" in out.err
    assert PASSWORD not in out.out and PASSWORD not in out.err
    assert _user_role_status(disabled_admin.email) == ("admin", "disabled")

    assert create_admin_main(
        ["--email", disabled_user.email, "--display-name", disabled_user.display_name]
    ) == 2
    out = capsys.readouterr()
    assert "already_admin" not in out.out
    assert "refused: existing user is not active" in out.err
    assert _user_role_status(disabled_user.email) == ("user", "disabled")


def test_admin_contract_openapi_mock_consistency() -> None:
    import json
    import yaml

    root = Path(__file__).resolve().parents[2]
    spec = yaml.safe_load((root / "API_OPENAPI_V1.yaml").read_text("utf-8"))
    assert "/admin/demo/reset" not in spec["paths"]
    job_path = spec["paths"]["/admin/jobs"]["get"]
    params = set()
    for parameter in job_path["parameters"]:
        if "name" in parameter:
            params.add(parameter["name"])
        else:
            name = parameter["$ref"].rsplit("/", 1)[-1]
            params.add(spec["components"]["parameters"][name]["name"])
    assert {"status", "task_type", "page", "size"} <= params

    schemas = spec["components"]["schemas"]
    summary_props = set(schemas["AdminJobSummary"]["properties"])
    allowed = {
        "id", "task_type", "status", "target_type", "target_id",
        "attempt", "max_attempts", "error_code", "error_summary",
        "queued_at", "started_at", "finished_at",
    }
    assert summary_props == allowed
    assert set(schemas["AdminJobPage"]["properties"]) == {"items", "page", "size", "total"}

    fixture = json.loads((root / "mock/fixtures/admin_jobs.json").read_text("utf-8"))
    for item in fixture["items"]:
        assert set(item) == allowed
    assert "SECRET" not in (root / "mock/fixtures/admin_jobs.json").read_text("utf-8")

    manifest = json.loads((root / "mock/fixtures/_manifest.json").read_text("utf-8"))
    endpoints = [m["endpoint"] for m in manifest["mappings"]]
    assert any("API-ADM-03" in endpoint for endpoint in endpoints)
    assert not any("API-ADM-02" in endpoint for endpoint in endpoints)

    contract = (root / "API_CONTRACT_V1.md").read_text("utf-8")
    assert "AdminJobSummary" in contract
    assert "ADM-02" in contract and "不实现" in contract
