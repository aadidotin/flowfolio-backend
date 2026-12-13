"""Auth API: registration, login, refresh rotation, logout and token checks."""

import uuid
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlmodel import Session, select

from app.core.security import create_access_token, create_refresh_token
from app.modules.auth.model import AuthSession, RefreshToken
from app.modules.user.model import User
from tests.conftest import DEFAULT_PASSWORD, bearer, last_code

AUTH = "/api/v1/auth"
ME = "/api/v1/users/me"


# --- Registration ---------------------------------------------------------------------


def test_register_creates_user_without_exposing_password(client: TestClient, db_session: Session) -> None:
    response = client.post(
        f"{AUTH}/register",
        json={"email": "  Ada@Example.COM ", "password": DEFAULT_PASSWORD, "full_name": "  Ada Lovelace "},
    )
    assert response.status_code == 202
    confirm = {"signup_ticket": response.json()["signup_ticket"], "code": last_code()}
    tokens = client.post(f"{AUTH}/register/confirm", json=confirm).json()
    body = client.get(ME, headers=bearer(tokens["access_token"])).json()
    assert body["email"] == "ada@example.com"
    assert body["full_name"] == "Ada Lovelace"
    assert set(body) == {"id", "email", "full_name", "email_verified", "created_at", "updated_at"}
    assert body["email_verified"] is True
    stored = db_session.exec(select(User)).one()
    assert stored.password_hash.startswith("$argon2")


def test_register_duplicate_email_is_case_insensitive(client: TestClient, register) -> None:  # type: ignore[no-untyped-def]
    register(email="ada@example.com")
    response = client.post(
        f"{AUTH}/register",
        json={"email": "ADA@example.com", "password": DEFAULT_PASSWORD, "full_name": "Other"},
    )
    assert response.status_code == 409
    assert response.json() == {"message": "An account with this email already exists"}


def test_register_validates_input(client: TestClient) -> None:
    response = client.post(f"{AUTH}/register", json={"email": "nope", "password": "short", "full_name": "  "})
    assert response.status_code == 422
    assert {e["field"] for e in response.json()["errors"]} == {"email", "password", "full_name"}


def test_timestamps_are_utc(register) -> None:  # type: ignore[no-untyped-def]
    body = register()
    assert body["created_at"].endswith(("Z", "+00:00"))


# --- Login --------------------------------------------------------------------------------


def test_login_returns_token_pair(register, login) -> None:  # type: ignore[no-untyped-def]
    register()
    tokens = login()
    assert tokens["token_type"] == "bearer"
    assert tokens["expires_in"] > 0 and tokens["refresh_token_expires_in"] > tokens["expires_in"]
    assert tokens["access_token"] != tokens["refresh_token"]


def test_login_email_is_case_insensitive(register, login) -> None:  # type: ignore[no-untyped-def]
    register(email="ada@example.com")
    assert login(email="ADA@Example.com")["access_token"]


def test_login_wrong_password_and_unknown_email_look_the_same(client: TestClient, register) -> None:  # type: ignore[no-untyped-def]
    register()
    wrong = client.post(f"{AUTH}/login", data={"username": "ada@example.com", "password": "wrong-password"})
    unknown = client.post(f"{AUTH}/login", data={"username": "who@example.com", "password": "wrong-password"})
    for response in (wrong, unknown):
        assert response.status_code == 401
        assert response.json() == {"message": "Incorrect email or password"}
        assert response.headers["WWW-Authenticate"] == "Bearer"


def test_login_disabled_account_is_forbidden(client: TestClient, register, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    register()
    db_session.exec(update(User).values(is_active=False))  # type: ignore[call-overload]
    response = client.post(f"{AUTH}/login", data={"username": "ada@example.com", "password": DEFAULT_PASSWORD})
    assert response.status_code == 403


def test_login_requires_form_fields(client: TestClient) -> None:
    response = client.post(f"{AUTH}/login", data={})
    assert response.status_code == 422
    assert {e["field"] for e in response.json()["errors"]} == {"username", "password"}


# --- Access tokens ------------------------------------------------------------------------


def test_protected_endpoint_requires_token(client: TestClient) -> None:
    response = client.get(ME)
    assert response.status_code == 401
    assert response.json() == {"message": "Not authenticated"}
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_garbage_token_is_rejected(client: TestClient) -> None:
    response = client.get(ME, headers=bearer("garbage"))
    assert response.status_code == 401
    assert response.json() == {"message": "Invalid or expired token"}


def test_refresh_token_cannot_be_used_as_access_token(client: TestClient, register, login) -> None:  # type: ignore[no-untyped-def]
    register()
    tokens = login()
    assert client.get(ME, headers=bearer(tokens["refresh_token"])).status_code == 401


def test_expired_access_token_is_rejected(client: TestClient, register, login, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    user_id = uuid.UUID(register()["id"])
    login()
    session_id = db_session.exec(select(AuthSession.id)).one()
    expired, _ = create_access_token(user_id, session_id, expires_delta=timedelta(seconds=-1))
    assert client.get(ME, headers=bearer(expired)).status_code == 401


def test_access_token_for_unknown_session_is_rejected(client: TestClient, register) -> None:  # type: ignore[no-untyped-def]
    user_id = uuid.UUID(register()["id"])
    token, _ = create_access_token(user_id, uuid.uuid4())
    assert client.get(ME, headers=bearer(token)).status_code == 401


def test_deactivated_user_loses_access_immediately(client: TestClient, register, login, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    register()
    tokens = login()
    assert client.get(ME, headers=bearer(tokens["access_token"])).status_code == 200
    db_session.exec(update(User).values(is_active=False))  # type: ignore[call-overload]
    assert client.get(ME, headers=bearer(tokens["access_token"])).status_code == 401
    assert client.post(f"{AUTH}/refresh", json={"refresh_token": tokens["refresh_token"]}).status_code == 401


# --- Refresh rotation -----------------------------------------------------------------------


def test_refresh_rotates_tokens(client: TestClient, register, login) -> None:  # type: ignore[no-untyped-def]
    register()
    first = login()
    response = client.post(f"{AUTH}/refresh", json={"refresh_token": first["refresh_token"]})
    assert response.status_code == 200
    second = response.json()
    assert second["refresh_token"] != first["refresh_token"]
    assert client.get(ME, headers=bearer(second["access_token"])).status_code == 200
    # The new refresh token works in turn.
    assert client.post(f"{AUTH}/refresh", json={"refresh_token": second["refresh_token"]}).status_code == 200


def test_reused_refresh_token_revokes_the_session(client: TestClient, register, login, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    register()
    first = login()
    second = client.post(f"{AUTH}/refresh", json={"refresh_token": first["refresh_token"]}).json()

    # The already-used token comes back (e.g. stolen): rejected, and the session is killed.
    reuse = client.post(f"{AUTH}/refresh", json={"refresh_token": first["refresh_token"]})
    assert reuse.status_code == 401
    assert client.post(f"{AUTH}/refresh", json={"refresh_token": second["refresh_token"]}).status_code == 401
    assert client.get(ME, headers=bearer(second["access_token"])).status_code == 401
    assert db_session.exec(select(AuthSession.revoke_reason)).one() == "refresh_token_reuse"


def test_expired_refresh_token_is_rejected(client: TestClient, register, login, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    register()
    tokens = login()
    db_session.exec(update(RefreshToken).values(expires_at=RefreshToken.expires_at - timedelta(days=30)))  # type: ignore[call-overload]
    assert client.post(f"{AUTH}/refresh", json={"refresh_token": tokens["refresh_token"]}).status_code == 401


def test_valid_jwt_that_was_never_issued_is_rejected(client: TestClient, register, login, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    user_id = uuid.UUID(register()["id"])
    login()
    session_id = db_session.exec(select(AuthSession.id)).one()
    unknown, _ = create_refresh_token(user_id, session_id, uuid.uuid4())
    assert client.post(f"{AUTH}/refresh", json={"refresh_token": unknown}).status_code == 401


def test_refresh_rejects_garbage_and_access_tokens(client: TestClient, register, login) -> None:  # type: ignore[no-untyped-def]
    register()
    tokens = login()
    for token in ("garbage", tokens["access_token"]):
        response = client.post(f"{AUTH}/refresh", json={"refresh_token": token})
        assert response.status_code == 401
        assert response.json() == {"message": "Invalid or expired refresh token"}


# --- Logout ------------------------------------------------------------------------------------


def test_logout_revokes_session_immediately(client: TestClient, register, login, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    register()
    tokens = login()
    response = client.post(f"{AUTH}/logout", json={"refresh_token": tokens["refresh_token"]})
    assert response.status_code == 204
    assert response.content == b""
    assert client.get(ME, headers=bearer(tokens["access_token"])).status_code == 401
    assert client.post(f"{AUTH}/refresh", json={"refresh_token": tokens["refresh_token"]}).status_code == 401
    assert db_session.exec(select(AuthSession.revoke_reason)).one() == "logout"


def test_logout_only_affects_its_own_session(client: TestClient, register, login) -> None:  # type: ignore[no-untyped-def]
    register()
    laptop, phone = login(), login()
    client.post(f"{AUTH}/logout", json={"refresh_token": laptop["refresh_token"]})
    assert client.get(ME, headers=bearer(laptop["access_token"])).status_code == 401
    assert client.get(ME, headers=bearer(phone["access_token"])).status_code == 200


def test_logout_is_idempotent(client: TestClient, register, login) -> None:  # type: ignore[no-untyped-def]
    register()
    tokens = login()
    for token in (tokens["refresh_token"], tokens["refresh_token"], "garbage"):
        assert client.post(f"{AUTH}/logout", json={"refresh_token": token}).status_code == 204


# --- Data lifecycle ------------------------------------------------------------------------------


def test_deleting_user_removes_sessions_and_tokens(register, login, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    register()
    login()
    db_session.delete(db_session.exec(select(User)).one())
    db_session.flush()
    assert db_session.exec(select(AuthSession)).all() == []
    assert db_session.exec(select(RefreshToken)).all() == []
