"""Production concerns: logging, deprecation headers, settings safety, maintenance, schema hygiene."""

import json
import logging
import os
import time
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlmodel import Session

from app.core.config import Settings, settings
from app.core.database import get_session
from app.core.logging import JsonFormatter, RequestIdFilter
from app.core.models import utcnow
from app.core.storage import LocalStorage
from app.main import API_VERSIONS, create_app
from app.maintenance import purge_auth_data, purge_orphan_files
from app.middlewares.deprecation import VersionDeprecation
from tests.conftest import bearer


# --- Logging ---------------------------------------------------------------------------------------------------


def test_access_log_line(client: TestClient, auth_headers, caplog: pytest.LogCaptureFixture) -> None:  # type: ignore[no-untyped-def]
    headers = auth_headers("ada@example.com")
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="app.access"):
        response = client.get("/api/v1/users/me?secret=query", headers=headers)
    [record] = [r for r in caplog.records if r.name == "app.access"]
    assert (record.method, record.path, record.status) == ("GET", "/api/v1/users/me", 200)  # no query string
    assert record.user_id == response.json()["id"]
    assert record.duration_ms >= 0 and record.client == "testclient"
    line = JsonFormatter().format(record)
    data = json.loads(line)
    assert data["request_id"] == response.headers["x-request-id"]
    assert data["path"] == "/api/v1/users/me" and data["user_id"] == record.user_id
    assert "Bearer" not in line and "secret" not in line


def test_access_log_without_user_and_on_errors(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="app.access"):
        client.get("/api/v1/users/me")
        client.get("/api/v1/nope")
    records = [r for r in caplog.records if r.name == "app.access"]
    assert [(r.status, r.user_id) for r in records] == [(401, None), (404, None)]


def test_json_formatter_includes_exceptions() -> None:
    try:
        raise ValueError("boom")
    except ValueError:
        record = logging.LogRecord("app.x", logging.ERROR, __file__, 1, "failed %s", ("here",), exc_info=True)
        import sys

        record.exc_info = sys.exc_info()
    RequestIdFilter().filter(record)
    data = json.loads(JsonFormatter().format(record))
    assert (data["level"], data["message"]) == ("ERROR", "failed here")
    assert "ValueError: boom" in data["exception"]


# --- Docs, deprecation and production settings -------------------------------------------------------------------


def _settings(**overrides: object) -> Settings:
    return settings.model_copy(update=overrides)


def test_docs_are_off_in_production_unless_enabled(db_session: Session) -> None:
    production = create_app(_settings(ENVIRONMENT="production", UPLOAD_DIR=Path("/srv/upload")))
    assert TestClient(production).get("/api/v1/openapi.json").status_code == 404
    enabled = create_app(_settings(ENVIRONMENT="production", UPLOAD_DIR=Path("/srv/upload"), EXPOSE_DOCS=True))
    assert TestClient(enabled).get("/api/v1/openapi.json").status_code == 200
    assert TestClient(create_app()).get("/api/v1/docs").status_code == 200  # development default


def test_unsafe_production_settings_are_refused() -> None:
    env = {
        "ENVIRONMENT": "production",
        "UPLOAD_DIR": "upload",
        "CORS_ORIGINS": '["*"]',
        "DATABASE_ECHO": "true",
        "EMAIL_BACKEND": "console",
        "FRONTEND_URL": "http://localhost:5173",
    }
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        with pytest.raises(ValueError) as error:
            Settings()  # type: ignore[call-arg]
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    message = str(error.value)
    assert "UPLOAD_DIR must be an absolute path" in message
    assert "no '*'" in message and "DATABASE_ECHO" in message
    assert "EMAIL_BACKEND must be smtp" in message and "FRONTEND_URL must be an https://" in message


def test_deprecated_version_headers(db_session: Session) -> None:
    deprecated = {"v1": VersionDeprecation(date(2027, 1, 1), date(2027, 7, 1), "https://example.com/migrate")}
    application = create_app(deprecated=deprecated)
    application.dependency_overrides[get_session] = lambda: db_session
    response = TestClient(application).get("/api/v1/health")
    assert response.headers["deprecation"] == "@1798761600"
    assert response.headers["sunset"] == "Thu, 01 Jul 2027 00:00:00 GMT"
    assert response.headers["link"] == '<https://example.com/migrate>; rel="deprecation"'
    assert "deprecation" not in TestClient(create_app()).get("/api/v1/nope").headers


# --- Maintenance ------------------------------------------------------------------------------------------------------


def test_purge_auth_data(client: TestClient, register, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    register("ada@example.com")
    client.post("/api/v1/auth/login", data={"username": "ada@example.com", "password": "wrong-password"})
    fresh = client.post("/api/v1/auth/login", data={"username": "ada@example.com", "password": "correct-horse-battery"}).json()
    old = client.post("/api/v1/auth/login", data={"username": "ada@example.com", "password": "correct-horse-battery"}).json()
    client.post("/api/v1/auth/login", data={"username": "zed@example.com", "password": "x"})
    # Age the second session: its token expired two days ago, and it was created long ago.
    db_session.execute(text(
        "UPDATE refresh_tokens SET expires_at = now() - interval '2 days' WHERE session_id = "
        "(SELECT id FROM auth_sessions ORDER BY created_at DESC LIMIT 1)"
    ))
    db_session.execute(text("UPDATE auth_sessions SET created_at = now() - interval '9 days'"))
    db_session.execute(text("UPDATE auth_attempts SET created_at = now() - interval '2 days'"))
    # Attempts left: Ada's registration, the code sent to her and Zed's failure
    # (Ada's failure was cleared by her login).
    assert purge_auth_data(db_session) == {"refresh_tokens": 1, "auth_sessions": 1, "auth_attempts": 3}
    assert client.get("/api/v1/users/me", headers=bearer(fresh["access_token"])).status_code == 200
    assert client.get("/api/v1/users/me", headers=bearer(old["access_token"])).status_code == 401
    assert purge_auth_data(db_session) == {"refresh_tokens": 0, "auth_sessions": 0, "auth_attempts": 0}


def test_purge_orphan_files(client: TestClient, auth_headers, storage: LocalStorage, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    headers = auth_headers("ada@example.com")
    ws = client.post("/api/v1/workspaces", json={"name": "W"}, headers=headers).json()
    kept = client.post(
        f"/api/v1/topics/{ws['root_topic_id']}/attachments/upload", files={"file": ("a.txt", b"keep")}, headers=headers
    ).json()
    directory = storage.root / "attachments"
    orphan = directory / uuid.uuid4().hex
    orphan.write_bytes(b"orphan")
    young_orphan = directory / uuid.uuid4().hex
    young_orphan.write_bytes(b"maybe still committing")
    partial = directory / f"{uuid.uuid4().hex}.part"
    partial.write_bytes(b"half")
    old = time.time() - 2 * 60 * 60
    for path in [*directory.iterdir()]:
        if path != young_orphan:
            os.utime(path, (old, old))
    assert purge_orphan_files(db_session, storage.root) == {"orphan_files": 1, "partial_files": 1}
    assert not orphan.exists() and not partial.exists() and young_orphan.exists()
    assert client.get(f"/api/v1/attachments/{kept['id']}/download", headers=headers).content == b"keep"
    assert purge_orphan_files(db_session, storage.root / "missing") == {"orphan_files": 0, "partial_files": 0}


# --- Schema hygiene --------------------------------------------------------------------------------------------------------


def test_every_foreign_key_has_an_index(db_session: Session) -> None:
    """PostgreSQL does not index foreign keys; without one, deletes of the parent
    scan the child table. Each FK's first column must lead some index."""
    missing = db_session.execute(text("""
        SELECT c.conrelid::regclass || '.' || c.conname
        FROM pg_constraint c
        WHERE c.contype = 'f' AND c.connamespace = 'public'::regnamespace
          AND NOT EXISTS (
            SELECT 1 FROM pg_index i WHERE i.indrelid = c.conrelid AND i.indkey[0] = c.conkey[1]
          )
    """)).scalars().all()
    assert missing == []
