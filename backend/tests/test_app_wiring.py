"""App wiring guard: every documented route must be mounted in app.main.

The module test suites build their own ``FastAPI()`` instance in
``tests/_m06m09_support.py`` and mount routers there, so they can pass while
the real service (``uvicorn app.main:app``) returns 404 for the same routes.
This test closes that blind spot by asserting against the real app's OpenAPI
schema, which is generated purely from the mounted routers (no DB needed).
"""

from app.main import app

# Endpoint inventory from API_CONTRACT_V1 §2.6/2.7/2.8 (M02/M03/M06/M09).
EXPECTED_ROUTES = [
    # M02 planning
    ("get", "/api/v1/plans"),
    ("post", "/api/v1/plans"),
    ("get", "/api/v1/plans/{plan_id}"),
    ("patch", "/api/v1/plans/{plan_id}"),
    ("get", "/api/v1/plans/{plan_id}/requirements"),
    ("post", "/api/v1/plans/{plan_id}/requirements"),
    ("patch", "/api/v1/requirements/{requirement_id}"),
    ("delete", "/api/v1/requirements/{requirement_id}"),
    # M03 property
    ("get", "/api/v1/plans/{plan_id}/properties"),
    ("post", "/api/v1/plans/{plan_id}/properties"),
    ("get", "/api/v1/properties/{property_id}"),
    ("patch", "/api/v1/properties/{property_id}"),
    ("get", "/api/v1/properties/{property_id}/overview"),
    # M06 communication
    ("get", "/api/v1/properties/{property_id}/communications"),
    ("post", "/api/v1/properties/{property_id}/communications"),
    ("get", "/api/v1/communications/{record_id}"),
    ("post", "/api/v1/communications/{record_id}/versions"),
    # M09 issue
    ("get", "/api/v1/properties/{property_id}/issues"),
    ("post", "/api/v1/properties/{property_id}/issues"),
    ("get", "/api/v1/issues/{issue_id}"),
    ("patch", "/api/v1/issues/{issue_id}"),
    ("post", "/api/v1/issues/{issue_id}/logs"),
    ("post", "/api/v1/issues/{issue_id}/links"),
]


def test_every_module_route_is_mounted_in_main_app():
    paths = app.openapi()["paths"]
    missing = [
        f"{method.upper()} {path}"
        for method, path in EXPECTED_ROUTES
        if path not in paths or method not in paths[path]
    ]
    assert not missing, (
        "routes are implemented but not mounted in app/main.py, so the real "
        "service returns 404: " + ", ".join(missing)
    )


def test_csrf_protected_writes_are_reachable_not_404():
    """A mounted write route answers 401/403/422, never 404.

    This proves the route reached the handler stack instead of falling through
    to the not-found path.
    """
    from fastapi.testclient import TestClient

    with TestClient(app, raise_server_exceptions=False) as client:
        for method, path in (
            ("post", "/api/v1/plans"),
            ("post", "/api/v1/plans/{plan_id}/properties"),
            ("post", "/api/v1/properties/{property_id}/issues"),
        ):
            url = path.replace(
                "{plan_id}", "00000000-0000-0000-0000-000000000001"
            ).replace("{property_id}", "00000000-0000-0000-0000-000000000002")
            response = client.request(method.upper(), url, json={})
            assert response.status_code in (401, 403, 422), (
                f"{method.upper()} {url} returned {response.status_code}; "
                "expected an auth/validation answer, not a missing route"
            )
