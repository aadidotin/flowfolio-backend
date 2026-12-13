"""Brute-force protection: failed logins per email and per client address, registrations per address."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, text
from sqlmodel import Session, select

from app.core.config import settings
from app.modules.auth.model import AuthAttempt
from tests.conftest import DEFAULT_PASSWORD

LOGIN = "/api/v1/auth/login"
REGISTER = "/api/v1/auth/register"


def login(client: TestClient, email: str, password: str):  # type: ignore[no-untyped-def]
    # Every TestClient request comes from the same address ("testclient").
    return client.post(LOGIN, data={"username": email, "password": password})


@pytest.fixture
def limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "LOGIN_MAX_FAILURES_PER_EMAIL", 3)
    monkeypatch.setattr(settings, "LOGIN_MAX_FAILURES_PER_IP", 5)
    monkeypatch.setattr(settings, "LOGIN_FAILURE_WINDOW_MINUTES", 15)
    monkeypatch.setattr(settings, "REGISTER_MAX_PER_IP_PER_HOUR", 3)


def test_email_is_locked_after_failures_even_with_right_password(client: TestClient, register, limits) -> None:  # type: ignore[no-untyped-def]
    register("ada@example.com")
    for _ in range(3):
        assert login(client, "ada@example.com", "wrong-password").status_code == 401
    response = login(client, "ADA@example.com", DEFAULT_PASSWORD)  # same account, any spelling
    assert response.status_code == 429
    assert response.json() == {"message": "Too many attempts. Try again later."}
    assert 14 * 60 < int(response.headers["retry-after"]) <= 15 * 60


def test_unknown_emails_are_counted_too(client: TestClient, limits) -> None:  # type: ignore[no-untyped-def]
    for _ in range(3):
        assert login(client, "nobody@example.com", "x").status_code == 401
    assert login(client, "nobody@example.com", "x").status_code == 429  # same answer as for real accounts


def test_success_resets_the_email_counter(client: TestClient, register, limits) -> None:  # type: ignore[no-untyped-def]
    register("ada@example.com")
    for _ in range(2):
        login(client, "ada@example.com", "wrong-password")
    assert login(client, "ada@example.com", DEFAULT_PASSWORD).status_code == 200
    for _ in range(2):
        assert login(client, "ada@example.com", "wrong-password").status_code == 401
    assert login(client, "ada@example.com", DEFAULT_PASSWORD).status_code == 200


def test_failures_expire_after_the_window(client: TestClient, register, limits, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    register("ada@example.com")
    for _ in range(3):
        login(client, "ada@example.com", "wrong-password")
    assert login(client, "ada@example.com", DEFAULT_PASSWORD).status_code == 429
    db_session.execute(text("UPDATE auth_attempts SET created_at = created_at - interval '16 minutes'"))
    assert login(client, "ada@example.com", DEFAULT_PASSWORD).status_code == 200


def test_client_address_is_limited_across_emails(client: TestClient, register, limits) -> None:  # type: ignore[no-untyped-def]
    register("ada@example.com")
    for i in range(5):
        assert login(client, f"user{i}@example.com", "x").status_code == 401
    assert login(client, "ada@example.com", DEFAULT_PASSWORD).status_code == 429


def test_register_is_limited_per_address(client: TestClient, limits, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    for i in range(3):
        body = {"email": f"u{i}@example.com", "password": DEFAULT_PASSWORD, "full_name": "U"}
        assert client.post(REGISTER, json=body).status_code == 202
    body = {"email": "u9@example.com", "password": DEFAULT_PASSWORD, "full_name": "U"}
    response = client.post(REGISTER, json=body)
    assert response.status_code == 429 and int(response.headers["retry-after"]) > 59 * 60
    # 409s count as attempts too (they would reveal registered emails).
    db_session.execute(text("DELETE FROM auth_attempts"))
    for _ in range(3):
        client.post(REGISTER, json={"email": "u0@example.com", "password": DEFAULT_PASSWORD, "full_name": "U"})
    assert client.post(REGISTER, json=body).status_code == 429


def test_throttled_request_records_nothing(client: TestClient, limits, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    for _ in range(3):
        login(client, "ada@example.com", "x")
    for _ in range(5):
        assert login(client, "ada@example.com", "x").status_code == 429
    assert db_session.exec(select(func.count()).select_from(AuthAttempt)).one() == 3
