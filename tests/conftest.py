"""Shared fixtures.

A throwaway database (`<DATABASE_NAME>_test`) is recreated once per test run and
migrated with Alembic, so tests also exercise the migrations. Each test runs in
an outer transaction that is rolled back afterwards; services may still call
commit(), which only releases a SAVEPOINT inside that transaction.
"""

import uuid
from collections.abc import Generator
from contextlib import nullcontext
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, text
from sqlmodel import Session, col, create_engine

from app.core import email
from app.core.config import settings
from app.core.database import build_engine, get_session, get_session_factory
from app.core.storage import LocalStorage, get_storage
from app.main import create_app
from app.modules.auth.model import AuthSession

TEST_DATABASE_NAME = f"{settings.DATABASE_NAME}_test"


def _recreate_test_database() -> None:
    admin = create_engine(settings.database_url("postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{TEST_DATABASE_NAME}" WITH (FORCE)'))
            conn.execute(text(f'CREATE DATABASE "{TEST_DATABASE_NAME}"'))
    finally:
        admin.dispose()


def _run_migrations(engine: Engine) -> None:
    # No ini file: avoids alembic's fileConfig() reconfiguring the app's loggers.
    config = Config()
    config.set_main_option("script_location", "alembic")
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "head")


@pytest.fixture(scope="session")
def engine() -> Generator[Engine, None, None]:
    _recreate_test_database()
    test_engine = build_engine(settings.database_url(TEST_DATABASE_NAME))
    _run_migrations(test_engine)
    yield test_engine
    test_engine.dispose()


@pytest.fixture
def db_session(engine: Engine) -> Generator[Session, None, None]:
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture(autouse=True)
def no_sample_data(monkeypatch: pytest.MonkeyPatch) -> None:
    """New test accounts start empty; tests of the sample data turn it back on."""
    monkeypatch.setattr(settings, "SAMPLE_DATA_ON_REGISTER", False)


@pytest.fixture(autouse=True)
def console_email(monkeypatch: pytest.MonkeyPatch) -> None:
    """Emails are captured (app.core.email.console_messages), never sent; no
    background outbox thread (it would use the real database)."""
    monkeypatch.setattr(settings, "EMAIL_BACKEND", "console")
    monkeypatch.setattr(settings, "EMAIL_OUTBOX_WORKER", False)
    # No live hub either (tests/test_live.py turns it on with a committed database).
    monkeypatch.setattr(settings, "LIVE_HUB", False)
    email.console_messages.clear()


@pytest.fixture
def storage(tmp_path: Path) -> LocalStorage:
    """Uploaded files go to a per-test temporary directory."""
    return LocalStorage(tmp_path / "upload")


@pytest.fixture
def app(db_session: Session, storage: LocalStorage) -> FastAPI:
    application = create_app()
    application.dependency_overrides[get_session] = lambda: db_session
    application.dependency_overrides[get_storage] = lambda: storage
    # Background tasks (sending email) use the test's session too.
    application.dependency_overrides[get_session_factory] = lambda: lambda: nullcontext(db_session)
    return application


@pytest.fixture
def client(app: FastAPI) -> Generator[TestClient, None, None]:
    # Unhandled errors must surface as the generic 500 response, not re-raise in the test.
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


# --- Auth helpers -------------------------------------------------------------------

DEFAULT_PASSWORD = "correct-horse-battery"


def last_code(to: str = "ada@example.com") -> str:
    """The newest sign-up code emailed to `to` (emails are captured, never sent)."""
    message = [m for m in email.console_messages if m.to == to][-1]
    assert message.subject.startswith("Your Lattice code: ")
    return message.subject.rsplit(" ", 1)[1]


@pytest.fixture
def start_signup(client: TestClient):  # type: ignore[no-untyped-def]
    """POST /auth/register: a pending sign-up (no account yet). Returns the 202 body."""

    def _start(email: str = "ada@example.com", password: str = DEFAULT_PASSWORD, full_name: str = "Ada Lovelace"):  # type: ignore[no-untyped-def]
        response = client.post(
            "/api/v1/auth/register", json={"email": email, "password": password, "full_name": full_name}
        )
        assert response.status_code == 202, response.text
        return response.json()

    return _start


@pytest.fixture
def register(client: TestClient, start_signup, db_session: Session):  # type: ignore[no-untyped-def]
    """Signs up and enters the emailed code: a confirmed account, not signed in
    (the sign-in the confirm made is removed). Returns its UserRead JSON."""

    def _register(email: str = "ada@example.com", password: str = DEFAULT_PASSWORD, full_name: str = "Ada Lovelace"):  # type: ignore[no-untyped-def]
        started = start_signup(email=email, password=password, full_name=full_name)
        response = client.post(
            "/api/v1/auth/register/confirm",
            json={"signup_ticket": started["signup_ticket"], "code": last_code(started["email"])},
        )
        assert response.status_code == 201, response.text
        me = client.get("/api/v1/users/me", headers=bearer(response.json()["access_token"]))
        assert me.status_code == 200, me.text
        db_session.execute(delete(AuthSession).where(col(AuthSession.user_id) == uuid.UUID(me.json()["id"])))
        return me.json()

    return _register


@pytest.fixture
def login(client: TestClient):  # type: ignore[no-untyped-def]
    def _login(email: str = "ada@example.com", password: str = DEFAULT_PASSWORD) -> dict:  # type: ignore[type-arg]
        response = client.post("/api/v1/auth/login", data={"username": email, "password": password})
        assert response.status_code == 200, response.text
        return response.json()

    return _login


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def auth_headers(register, login):  # type: ignore[no-untyped-def]
    """Signs a user up (code entered) and logs them in; returns their
    Authorization header."""

    def _auth_headers(email: str = "ada@example.com", full_name: str = "Ada Lovelace") -> dict[str, str]:
        register(email=email, full_name=full_name)
        return bearer(login(email=email)["access_token"])

    return _auth_headers
