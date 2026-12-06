import logging
from pathlib import Path

from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy.exc import OperationalError

from app.core.settings import Settings
from app.main import create_app
from app.shared.errors import AppError
from app.shared.request_context import bind_request_context, current_user_id


def _app(tmp_path: Path):
    return create_app(
        Settings(
            _env_file=None,
            database_url="postgresql+psycopg://rentmate:change-me@127.0.0.1:1/rentmate",
            storage_dir=str(tmp_path / "uploads"),
            llm_enabled=False,
        )
    )


def test_app_error_serializes_the_envelope(tmp_path: Path) -> None:
    app = _app(tmp_path)

    @app.get("/_test/conflict")
    def conflict() -> None:
        raise AppError(
            "STATE_ILLEGAL",
            "该信息项不是待复核状态",
            http_status=409,
            details={"current_status": "confirmed"},
        )

    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        response = client.get("/_test/conflict")

    body = response.json()
    assert response.status_code == 409
    assert body == {
        "code": "STATE_ILLEGAL",
        "message": "该信息项不是待复核状态",
        "details": {"current_status": "confirmed"},
        "request_id": response.headers["x-request-id"],
    }
    assert body["request_id"].startswith("req_")


def test_app_error_details_are_null_when_omitted(tmp_path: Path) -> None:
    app = _app(tmp_path)

    @app.get("/_test/missing")
    def missing() -> None:
        raise AppError("NOT_FOUND", "资源不存在")

    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        response = client.get("/_test/missing")

    body = response.json()
    assert response.status_code == 404
    assert "details" in body
    assert body["details"] is None
    assert set(body) == {"code", "message", "details", "request_id"}


def test_app_error_rejects_mismatched_status() -> None:
    try:
        AppError("AUTH_REQUIRED", "请先登录", http_status=500)
    except ValueError:
        return
    raise AssertionError("mismatched status was accepted")


def test_app_error_rejects_success_codes_and_unknown_codes() -> None:
    for code in ("IDEMPOTENT_REPLAY", "JOB_FAILED", "TOO_MANY_REQUESTS"):
        try:
            AppError(code, "不能作为错误抛出")
        except ValueError:
            continue
        raise AssertionError(f"{code} was accepted")


def test_missing_field_becomes_validation_failed(tmp_path: Path) -> None:
    app = _app(tmp_path)

    class Payload(BaseModel):
        name: str
        password: str

    @app.post("/_test/validate")
    def validate(payload: Payload) -> dict[str, bool]:
        return {"ok": True, "has_password": bool(payload.password)}

    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        response = client.post("/_test/validate", json={"password": "s3cret-value"})

    body = response.json()
    assert response.status_code == 422
    assert body["code"] == "VALIDATION_FAILED"
    assert body["details"] == [{"field": "name", "issue": "required"}]
    assert "detail" not in body
    assert "s3cret-value" not in response.text
    assert body["request_id"] == response.headers["x-request-id"]


def test_unhandled_exception_hides_the_message(tmp_path: Path, caplog) -> None:
    app = _app(tmp_path)

    @app.get("/_test/boom")
    def boom() -> None:
        raise RuntimeError("session=s3cret-token")

    with caplog.at_level(logging.ERROR, logger="rentmate.error"):
        with TestClient(app, headers={"Origin": "http://testserver"}) as client:
            response = client.get("/_test/boom")

    body = response.json()
    assert response.status_code == 500
    assert body["code"] == "INTERNAL_ERROR"
    assert body["message"] == "系统繁忙"
    assert body["details"] is None
    assert "s3cret-token" not in response.text
    assert "s3cret-token" not in caplog.text
    assert body["request_id"] == response.headers["x-request-id"]
    assert body["request_id"].startswith("req_")


def test_unknown_path_is_not_found(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        response = client.get("/does-not-exist")

    body = response.json()
    assert response.status_code == 404
    assert body["code"] == "NOT_FOUND"
    assert body["details"] is None
    assert "detail" not in body
    assert body["request_id"] == response.headers["x-request-id"]


def test_method_not_allowed_stays_405(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        response = client.post("/healthz")

    body = response.json()
    assert response.status_code == 405
    assert body["detail"] == "Method Not Allowed"
    assert body.get("code") != "NOT_FOUND"


def test_success_response_has_server_request_id(tmp_path: Path) -> None:
    app = _app(tmp_path)

    @app.get("/_test/ok")
    def ok() -> dict[str, bool]:
        return {"ok": True}

    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        response = client.get("/_test/ok", headers={"X-Request-Id": "client-picked"})

    assert response.status_code == 200
    request_id = response.headers["x-request-id"]
    assert request_id.startswith("req_")
    assert request_id != "client-picked"


def test_healthz_keeps_its_503_body(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        response = client.get("/healthz")

    assert response.status_code == 503
    assert response.json() == {
        "status": "degraded",
        "checks": {"database": "error", "storage": "ok"},
    }
    assert response.headers["x-request-id"].startswith("req_")


class _DbOrigin(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


def _db_operational_error(sqlstate: str) -> OperationalError:
    return OperationalError("SELECT 1", {}, _DbOrigin(sqlstate))


def test_database_lock_timeout_maps_to_503(tmp_path: Path) -> None:
    app = _app(tmp_path)

    @app.get("/_test/db-lock-timeout")
    def db_lock_timeout() -> None:
        raise _db_operational_error("55P03")

    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        response = client.get("/_test/db-lock-timeout")

    assert response.status_code == 503
    assert response.json() == {
        "code": "SERVICE_UNAVAILABLE",
        "message": "系统繁忙，请稍后重试",
        "details": None,
        "request_id": response.headers["x-request-id"],
    }


def test_idle_in_transaction_timeout_maps_to_503(tmp_path: Path) -> None:
    app = _app(tmp_path)

    @app.get("/_test/db-idle-timeout")
    def db_idle_timeout() -> None:
        raise _db_operational_error("25P03")

    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        response = client.get("/_test/db-idle-timeout")

    assert response.status_code == 503
    assert response.json()["code"] == "SERVICE_UNAVAILABLE"


def test_other_database_errors_stay_500(tmp_path: Path) -> None:
    app = _app(tmp_path)

    @app.get("/_test/db-unknown")
    def db_unknown() -> None:
        raise _db_operational_error("XX000")

    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        response = client.get("/_test/db-unknown")

    assert response.status_code == 500
    assert response.json()["code"] == "INTERNAL_ERROR"


def test_request_context_does_not_leak(tmp_path: Path) -> None:
    app = _app(tmp_path)

    @app.get("/_test/bind")
    def bind() -> dict[str, str | None]:
        bind_request_context(user_id="user-1")
        return {"user_id": current_user_id()}

    @app.get("/_test/who")
    def who() -> dict[str, str | None]:
        return {"user_id": current_user_id()}

    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        first = client.get("/_test/bind")
        second = client.get("/_test/who")

    assert first.json()["user_id"] == "user-1"
    assert second.json()["user_id"] is None
