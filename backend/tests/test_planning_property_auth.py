"""M02/M03 real-auth integration: ownership isolation through mounted routers."""

from pathlib import Path

from fastapi.testclient import TestClient

from app.core.settings import Settings
from app.main import create_app
from tests import _m02m03_support as support


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        database_url=__import__("os").environ["DATABASE_URL"],
        storage_dir=str(tmp_path / "uploads"),
        llm_enabled=False,
        allow_register=True,
        cookie_secure=False,
        session_absolute_ttl_seconds=None,
        session_idle_ttl_seconds=None,
    )


def _register(client: TestClient, email: str) -> None:
    response = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "E2ePass123!", "display_name": "M02 Tester"},
    )
    assert response.status_code == 200, response.text


def _csrf(client: TestClient) -> dict[str, str]:
    token = client.cookies.get("csrf_token")
    assert token
    return {"x-csrf-token": token}


def test_plan_and_property_ownership_is_enforced(tmp_path: Path) -> None:
    support.purge()
    try:
        with TestClient(create_app(_settings(tmp_path)), headers={"Origin": "http://testserver"}) as client:
            _register(client, "m02m03-auth-owner@m02m03-test.example.com")
            created = client.post(
                "/api/v1/plans",
                json={"name": "m02m03-auth-plan", "city": "上海", "area": "徐汇"},
                headers=_csrf(client),
            )
            assert created.status_code == 201, created.text
            plan_id = created.json()["id"]

            prop = client.post(
                f"/api/v1/plans/{plan_id}/properties",
                json={"name": "RentMate auth property"},
                headers=_csrf(client),
            )
            assert prop.status_code == 201, prop.text
            property_id = prop.json()["id"]

            client.cookies.clear()
            _register(client, "m02m03-auth-other@m02m03-test.example.com")

            assert client.get(f"/api/v1/plans/{plan_id}").status_code == 404
            assert client.get(f"/api/v1/properties/{property_id}").status_code == 404
            assert (
                client.patch(
                    f"/api/v1/properties/{property_id}",
                    json={"name": "hijack"},
                    headers=_csrf(client),
                ).status_code
                == 404
            )
            assert (
                client.post(
                    f"/api/v1/plans/{plan_id}/properties",
                    json={"name": "hijack"},
                    headers=_csrf(client),
                ).status_code
                == 404
            )
    finally:
        support.purge()
