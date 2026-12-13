"""Sign-up: the account is created only once the emailed code is entered.

`POST /auth/register` stores a pending sign-up behind a private ticket;
`POST /auth/register/confirm` with the ticket and the code creates the
(confirmed) account and signs in. See web-UI
docs/superpowers/specs/2026-12-11-signup-after-confirmation-design.md.
"""

import secrets
import threading
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, text
from sqlmodel import Session, col, select

from app.core import email
from app.core.config import settings
from app.core.models import utcnow
from app.core.security import hash_code, hash_password, hash_token
from app.exceptions import AppException
from app.modules.auth.model import AuthAttempt, AuthSession, PendingSignup
from app.modules.auth.v1.schema import RegisterRequest
from app.modules.auth.v1.service import AuthService
from app.modules.email.model import EmailOutbox
from app.modules.user.model import User
from app.modules.workspace.model import Workspace
from tests.conftest import DEFAULT_PASSWORD, bearer, last_code

AUTH = "/api/v1/auth"
ME = "/api/v1/users/me"


def confirm(client: TestClient, ticket: str, code: str):  # type: ignore[no-untyped-def]
    return client.post(f"{AUTH}/register/confirm", json={"signup_ticket": ticket, "code": code})


def wrong(code: str) -> str:
    return "000000" if code != "000000" else "111111"


def codes_sent(to: str = "ada@example.com") -> int:
    return len([m for m in email.console_messages if m.to == to])


def test_register_creates_no_account(client: TestClient, start_signup, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    body = start_signup()
    assert set(body) == {"signup_ticket", "email", "resend_in"}
    assert body["email"] == "ada@example.com"
    assert body["resend_in"] == 60
    assert db_session.exec(select(User)).all() == []
    assert len(db_session.exec(select(PendingSignup)).all()) == 1
    code = last_code()
    assert len(code) == 6 and code.isdigit()


def test_ticket_and_code_stored_only_as_hashes(client: TestClient, start_signup, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    ticket = start_signup()["signup_ticket"]
    pending = db_session.exec(select(PendingSignup)).one()
    code = last_code()
    assert pending.ticket_hash == hash_token(ticket)
    assert pending.code_hash == hash_code(pending.id, code)
    stored = " ".join(str(v) for v in pending.model_dump().values())
    assert ticket not in stored and code not in stored
    assert pending.password_hash != DEFAULT_PASSWORD


def test_right_code_creates_the_account_and_signs_in(
    client: TestClient, start_signup, login, db_session: Session, monkeypatch  # type: ignore[no-untyped-def]
) -> None:
    monkeypatch.setattr(settings, "SAMPLE_DATA_ON_REGISTER", True)
    ticket = start_signup()["signup_ticket"]
    response = confirm(client, ticket, last_code())
    assert response.status_code == 201, response.text
    tokens = response.json()
    assert tokens["access_token"] and tokens["refresh_token"]
    me = client.get(ME, headers=bearer(tokens["access_token"])).json()
    assert me["email_verified"] is True and me["full_name"] == "Ada Lovelace"
    assert db_session.exec(select(PendingSignup)).all() == []
    user = db_session.exec(select(User)).one()
    assert db_session.exec(select(Workspace).where(col(Workspace.owner_id) == user.id)).all() != []
    assert login()["access_token"]


def test_wrong_code_then_spent_after_five_tries(client: TestClient, start_signup) -> None:  # type: ignore[no-untyped-def]
    ticket = start_signup()["signup_ticket"]
    bad = wrong(last_code())
    for _ in range(4):
        response = confirm(client, ticket, bad)
        assert response.status_code == 422
        assert response.json()["errors"][0]["field"] == "code"
    response = confirm(client, ticket, bad)
    assert response.status_code == 400 and response.json()["data"] == {"code": "code_spent"}
    response = confirm(client, ticket, last_code())
    assert response.status_code == 400 and response.json()["data"] == {"code": "code_spent"}


def test_expired_code(client: TestClient, start_signup, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    ticket = start_signup()["signup_ticket"]
    db_session.execute(text("UPDATE pending_signups SET code_expires_at = now() - interval '1 second'"))
    response = confirm(client, ticket, last_code())
    assert response.status_code == 400 and response.json()["data"] == {"code": "code_expired"}


def test_unknown_or_expired_ticket(client: TestClient, start_signup, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    response = confirm(client, secrets.token_urlsafe(32), "123456")
    assert response.status_code == 400 and response.json()["data"] == {"code": "signup_expired"}
    ticket = start_signup()["signup_ticket"]
    db_session.execute(text("UPDATE pending_signups SET expires_at = now() - interval '1 second'"))
    response = confirm(client, ticket, last_code())
    assert response.status_code == 400 and response.json()["data"] == {"code": "signup_expired"}
    assert response.json()["message"] == "This sign-up has expired. Please sign up again."
    # (The failed request rolled the test's change back with it.)
    db_session.execute(text("UPDATE pending_signups SET expires_at = now() - interval '1 second'"))
    response = client.post(f"{AUTH}/register/resend", json={"signup_ticket": ticket})
    assert response.status_code == 400 and response.json()["data"] == {"code": "signup_expired"}


def test_resend_waits_a_minute_and_replaces_the_code(client: TestClient, start_signup, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    ticket = start_signup()["signup_ticket"]
    first = last_code()
    response = client.post(f"{AUTH}/register/resend", json={"signup_ticket": ticket})
    assert response.status_code == 429 and int(response.headers["Retry-After"]) > 0
    db_session.execute(
        text(
            "UPDATE pending_signups SET code_sent_at = code_sent_at - interval '61 seconds', "
            "expires_at = now() + interval '1 hour'"
        )
    )
    response = client.post(f"{AUTH}/register/resend", json={"signup_ticket": ticket})
    assert response.status_code == 204
    pending = db_session.exec(select(PendingSignup).execution_options(populate_existing=True)).one()
    assert pending.expires_at > utcnow() + timedelta(hours=settings.PENDING_SIGNUP_HOURS) - timedelta(minutes=1)
    second = last_code()
    if second != first:
        assert confirm(client, ticket, first).status_code == 422
    assert confirm(client, ticket, second).status_code == 201


def test_resend_at_most_five_codes_an_hour(client: TestClient, start_signup, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    ticket = start_signup()["signup_ticket"]
    for _ in range(4):
        db_session.execute(text("UPDATE pending_signups SET code_sent_at = code_sent_at - interval '61 seconds'"))
        assert client.post(f"{AUTH}/register/resend", json={"signup_ticket": ticket}).status_code == 204
    db_session.execute(text("UPDATE pending_signups SET code_sent_at = code_sent_at - interval '61 seconds'"))
    response = client.post(f"{AUTH}/register/resend", json={"signup_ticket": ticket})
    assert response.status_code == 429
    assert codes_sent() == 5


def test_reregistering_replaces_the_pending_signup(client: TestClient, start_signup, login, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    first = start_signup()["signup_ticket"]
    first_id = db_session.exec(select(PendingSignup)).one().id
    second = start_signup(full_name="Ada B", password="another-password-1")["signup_ticket"]
    pending = db_session.exec(select(PendingSignup).execution_options(populate_existing=True)).one()
    assert pending.id == first_id
    response = confirm(client, first, last_code())
    assert response.status_code == 400 and response.json()["data"] == {"code": "signup_expired"}
    response = confirm(client, second, last_code())
    assert response.status_code == 201
    assert client.get(ME, headers=bearer(response.json()["access_token"])).json()["full_name"] == "Ada B"
    assert login(password="another-password-1")["access_token"]


def test_accepted_risk_reregistering_after_the_code_budget(client: TestClient, start_signup) -> None:  # type: ignore[no-untyped-def]
    """Accepted risk (spec): anyone may re-register an email; after 5 codes in an
    hour no more go out, but the code already sent keeps working."""
    for _ in range(5):
        body = start_signup()
    assert codes_sent() == 5
    fifth = last_code()
    sixth = start_signup()
    assert codes_sent() == 5, "no sixth code"
    assert sixth["resend_in"] > 60
    assert confirm(client, sixth["signup_ticket"], fifth).status_code == 201
    assert body["signup_ticket"] != sixth["signup_ticket"]


def test_register_over_an_existing_account(client: TestClient, register, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    register()
    response = client.post(
        f"{AUTH}/register", json={"email": "ada@example.com", "password": DEFAULT_PASSWORD, "full_name": "Other"}
    )
    assert response.status_code == 409
    assert db_session.exec(select(PendingSignup)).all() == []


def test_register_normalises_the_email(client: TestClient, register, start_signup, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    register()
    response = client.post(
        f"{AUTH}/register", json={"email": " Ada@Example.com ", "password": DEFAULT_PASSWORD, "full_name": "Other"}
    )
    assert response.status_code == 409
    start_signup(email="grace@example.com")
    assert start_signup(email=" Grace@Example.COM ")["email"] == "grace@example.com"
    assert len(db_session.exec(select(PendingSignup)).all()) == 1


def test_confirm_after_the_email_got_an_account(client: TestClient, start_signup, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    ticket = start_signup()["signup_ticket"]
    db_session.add(
        User(email="ada@example.com", full_name="Ada", password_hash=hash_password("x" * 12), email_verified_at=utcnow())
    )
    db_session.flush()
    response = confirm(client, ticket, last_code())
    assert response.status_code == 409
    assert db_session.exec(select(PendingSignup)).all() == []
    assert len(db_session.exec(select(User)).all()) == 1


def test_concurrent_confirms_create_one_account(engine: Engine, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Two confirms of one ticket at once (double click, two tabs): one account."""
    address = f"race-{secrets.token_hex(4)}@example.com"
    # Called directly, the service only queues its email: fix the code instead.
    monkeypatch.setattr("app.modules.auth.v1.service.new_code", lambda: "123456")
    try:
        with Session(engine) as session:
            started = AuthService(session).start_signup(
                RegisterRequest(email=address, password=DEFAULT_PASSWORD, full_name="Race")
            )
        code = "123456"
        results: list[str] = []
        barrier = threading.Barrier(2)

        def attempt() -> None:
            with Session(engine) as session:
                barrier.wait()
                try:
                    AuthService(session).confirm_signup(started.signup_ticket, code)
                    results.append("ok")
                except AppException as error:
                    results.append(str((error.data or {}).get("code", error.status_code)))

        threads = [threading.Thread(target=attempt) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(results) == ["ok", "signup_expired"]
        with Session(engine) as session:
            assert len(session.exec(select(User).where(col(User.email) == address)).all()) == 1
    finally:
        with Session(engine) as session:
            session.execute(delete(User).where(col(User.email) == address))
            session.execute(delete(PendingSignup).where(col(PendingSignup.email) == address))
            session.execute(delete(AuthAttempt).where(col(AuthAttempt.email) == address))
            session.execute(delete(EmailOutbox).where(col(EmailOutbox.to_address) == address))
            session.commit()


def test_login_with_a_pending_signup(client: TestClient, start_signup, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    old = start_signup()["signup_ticket"]
    response = client.post(f"{AUTH}/login", data={"username": "ada@example.com", "password": DEFAULT_PASSWORD})
    assert response.status_code == 403
    data = response.json()["data"]
    assert data["code"] == "signup_pending"
    assert data["email"] == "ada@example.com"
    assert data["signup_ticket"] and data["signup_ticket"] != old
    assert isinstance(data["resend_in"], int)
    assert db_session.exec(select(AuthSession)).all() == []
    response = confirm(client, old, last_code())
    assert response.status_code == 400 and response.json()["data"] == {"code": "signup_expired"}
    assert confirm(client, data["signup_ticket"], last_code()).status_code == 201


def test_login_with_a_pending_signup_and_a_wrong_password(client: TestClient, start_signup, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    start_signup()
    response = client.post(f"{AUTH}/login", data={"username": "ada@example.com", "password": "not-the-password"})
    assert response.status_code == 401
    assert response.json()["message"] == "Incorrect email or password"
    failures = db_session.exec(
        select(AuthAttempt).where(col(AuthAttempt.kind) == "login_failure", col(AuthAttempt.email) == "ada@example.com")
    ).all()
    assert len(failures) == 1


def test_per_ip_signup_limit_still_applies(client: TestClient, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(settings, "REGISTER_MAX_PER_IP_PER_HOUR", 3)
    for n in range(3):
        response = client.post(
            f"{AUTH}/register", json={"email": f"p{n}@example.com", "password": DEFAULT_PASSWORD, "full_name": "P"}
        )
        assert response.status_code == 202
    response = client.post(
        f"{AUTH}/register", json={"email": "p9@example.com", "password": DEFAULT_PASSWORD, "full_name": "P"}
    )
    assert response.status_code == 429


def test_old_confirmation_endpoints_are_gone(client: TestClient, register, auth_headers) -> None:  # type: ignore[no-untyped-def]
    headers = auth_headers("ada@example.com")
    for path in ("/verify-email", "/verify-email/resend"):
        response = client.post(f"{AUTH}{path}", json={"code": "123456"}, headers=headers)
        assert response.status_code in (404, 405), path


def test_maintenance_purges_expired_pending_signups(client: TestClient, start_signup, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    from app.maintenance import purge_pending_signups

    start_signup(email="old@example.com")
    start_signup(email="new@example.com")
    db_session.execute(
        text("UPDATE pending_signups SET expires_at = now() - interval '1 second' WHERE email = 'old@example.com'")
    )
    assert purge_pending_signups(db_session) == {"pending_signups": 1}
    remaining = db_session.exec(select(PendingSignup.email)).all()
    assert remaining == ["new@example.com"]


def test_code_is_six_digits_in_the_email_and_lasts_fifteen_minutes(
    client: TestClient, start_signup, db_session: Session  # type: ignore[no-untyped-def]
) -> None:
    ticket = start_signup()["signup_ticket"]
    assert last_code() in email.console_messages[-1].text
    pending = db_session.exec(select(PendingSignup)).one()
    assert timedelta(minutes=14) < pending.code_expires_at - pending.code_sent_at <= timedelta(minutes=15)
    for bad in ("12345", "abcdef", "1234567"):
        response = confirm(client, ticket, bad)
        assert response.status_code == 422 and response.json()["errors"][0]["field"] == "code", bad
