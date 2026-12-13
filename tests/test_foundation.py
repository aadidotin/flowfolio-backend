"""Phase 1 foundation: versioned routing, error conventions, middleware, database."""

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlmodel import Session

from app.core.database import get_session
from app.exceptions import ConflictError, NotFoundError

V1 = "/api/v1"


class _Payload(BaseModel):
    name: str = Field(min_length=1)
    size: int


def _add_probe_routes(app: FastAPI) -> None:
    """Routes that exist only in tests, to exercise the global error handlers."""
    router = APIRouter()

    @router.post("/probe/validate")
    def validate(payload: _Payload) -> dict[str, str]:
        return {"name": payload.name}

    @router.get("/probe/not-found")
    def not_found() -> None:
        raise NotFoundError("Workspace not found")

    @router.get("/probe/conflict")
    def conflict() -> None:
        raise ConflictError("Already exists", data={"id": "abc"})

    @router.get("/probe/crash")
    def crash() -> None:
        raise RuntimeError("secret internal detail: /srv/app password=hunter2")

    app.include_router(router, prefix=V1)


@pytest.fixture
def probe_client(app: FastAPI) -> TestClient:
    _add_probe_routes(app)
    return TestClient(app, raise_server_exceptions=False)


# --- Versioning and docs ---------------------------------------------------


def test_health_is_versioned_and_reports_database(client: TestClient) -> None:
    response = client.get(f"{V1}/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_unversioned_route_is_not_exposed(client: TestClient) -> None:
    assert client.get("/health").status_code == 404


def test_openapi_and_docs_are_under_v1(client: TestClient) -> None:
    schema = client.get(f"{V1}/openapi.json")
    assert schema.status_code == 200
    assert f"{V1}/health" in schema.json()["paths"]
    assert client.get(f"{V1}/docs").status_code == 200
    assert client.get("/docs").status_code == 404


def test_no_unversioned_docs(client: TestClient) -> None:
    assert client.get("/openapi.json").status_code == 404
    assert client.get("/redoc").status_code == 404


def test_v1_schema_contains_only_v1_api_routes(client: TestClient) -> None:
    schema = client.get(f"{V1}/openapi.json").json()
    assert schema["info"]["version"] == "v1"
    assert all(path.startswith(f"{V1}/") for path in schema["paths"])
    # The docs endpoints themselves are not part of the API contract.
    assert not any(path.endswith(("/openapi.json", "/docs", "/redoc")) for path in schema["paths"])


@pytest.fixture
def two_version_client(db_session: Session) -> TestClient:
    """An app serving v1 plus a test-only v2 whose /items contract differs."""
    from app.main import create_app
    from app.routers import v1

    v2 = APIRouter(prefix="/api/v2")

    @v2.get("/items", tags=["Items"])
    def list_items_v2() -> dict[str, int]:
        return {"version": 2}

    application = create_app(versions={"v1": v1.api_router, "v2": v2})
    application.dependency_overrides[get_session] = lambda: db_session
    return TestClient(application, raise_server_exceptions=False)


def test_versions_are_routed_side_by_side(two_version_client: TestClient) -> None:
    assert two_version_client.get(f"{V1}/health").status_code == 200
    assert two_version_client.get("/api/v2/items").json() == {"version": 2}
    assert two_version_client.get(f"{V1}/items").status_code == 404


def test_each_version_has_its_own_docs(two_version_client: TestClient) -> None:
    v1_paths = set(two_version_client.get(f"{V1}/openapi.json").json()["paths"])
    v2_schema = two_version_client.get("/api/v2/openapi.json").json()
    assert f"{V1}/health" in v1_paths and "/api/v2/items" not in v1_paths
    assert set(v2_schema["paths"]) == {"/api/v2/items"}
    assert v2_schema["info"]["version"] == "v2"
    for prefix in (V1, "/api/v2"):
        for page in ("docs", "redoc"):
            response = two_version_client.get(f"{prefix}/{page}")
            assert response.status_code == 200
            assert f"{prefix}/openapi.json" in response.text


def test_health_reports_503_when_database_is_down(app: FastAPI, client: TestClient) -> None:
    class BrokenSession:
        def exec(self, *args: object, **kwargs: object) -> None:
            raise ConnectionError("database unreachable")

    app.dependency_overrides[get_session] = lambda: BrokenSession()
    response = client.get(f"{V1}/health")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "database": "unavailable"}


# --- Error conventions ------------------------------------------------------


def test_validation_errors_are_flattened(probe_client: TestClient) -> None:
    response = probe_client.post(f"{V1}/probe/validate", json={"name": "", "size": "big"})
    assert response.status_code == 422
    body = response.json()
    assert body["message"] == "Validation failed"
    assert {e["field"] for e in body["errors"]} == {"name", "size"}
    assert all(set(e) == {"field", "message"} for e in body["errors"])
    assert "data" not in body


def test_app_exception_uses_its_status_and_message(probe_client: TestClient) -> None:
    response = probe_client.get(f"{V1}/probe/not-found")
    assert response.status_code == 404
    assert response.json() == {"message": "Workspace not found"}


def test_app_exception_can_carry_data(probe_client: TestClient) -> None:
    response = probe_client.get(f"{V1}/probe/conflict")
    assert response.status_code == 409
    assert response.json() == {"message": "Already exists", "data": {"id": "abc"}}


def test_unhandled_exception_returns_generic_500_without_leaking(probe_client: TestClient) -> None:
    response = probe_client.get(f"{V1}/probe/crash")
    assert response.status_code == 500
    assert response.json() == {"message": "Internal server error"}
    assert "hunter2" not in response.text
    assert response.headers.get("X-Request-ID")


def test_unknown_route_uses_error_shape(client: TestClient) -> None:
    response = client.get(f"{V1}/does-not-exist")
    assert response.status_code == 404
    assert response.json() == {"message": "Not Found"}


def test_wrong_method_uses_error_shape(client: TestClient) -> None:
    response = client.delete(f"{V1}/health")
    assert response.status_code == 405
    assert response.json() == {"message": "Method Not Allowed"}


# --- Middleware ---------------------------------------------------------------


def test_request_id_is_generated(client: TestClient) -> None:
    first = client.get(f"{V1}/health").headers.get("X-Request-ID")
    second = client.get(f"{V1}/health").headers.get("X-Request-ID")
    assert first and second and first != second


def test_valid_incoming_request_id_is_echoed(client: TestClient) -> None:
    response = client.get(f"{V1}/health", headers={"X-Request-ID": "trace-123.abc"})
    assert response.headers["X-Request-ID"] == "trace-123.abc"


def test_malformed_incoming_request_id_is_replaced(client: TestClient) -> None:
    response = client.get(f"{V1}/health", headers={"X-Request-ID": "bad id\twith spaces"})
    assert response.headers["X-Request-ID"] != "bad id\twith spaces"


def test_error_responses_carry_a_single_request_id(probe_client: TestClient) -> None:
    response = probe_client.get(f"{V1}/probe/not-found", headers={"X-Request-ID": "err-1"})
    assert response.headers.get_list("X-Request-ID") == ["err-1"]


def test_cors_allows_frontend_origin(client: TestClient) -> None:
    response = client.options(
        f"{V1}/health",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"},
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"

    simple = client.get(f"{V1}/health", headers={"Origin": "http://localhost:5173"})
    exposed = {h.strip().lower() for h in simple.headers["access-control-expose-headers"].split(",")}
    assert {"x-request-id", "retry-after", "content-disposition", "deprecation", "sunset", "link"} <= exposed


def test_cors_rejects_unknown_origin(client: TestClient) -> None:
    response = client.get(f"{V1}/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in response.headers


# --- Database -------------------------------------------------------------------


def test_database_sessions_use_utc(db_session: Session) -> None:
    timezone = db_session.exec(text("SELECT current_setting('TimeZone')")).one()  # type: ignore[call-overload]
    assert timezone[0] == "UTC"


def test_tests_run_against_the_test_database(db_session: Session) -> None:
    name = db_session.exec(text("SELECT current_database()")).one()  # type: ignore[call-overload]
    assert name[0].endswith("_test")
