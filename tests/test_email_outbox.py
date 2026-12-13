"""Email sending: the outbox, retries and the SMTP backend (docs/Collaboration_Design.md §7)."""

import smtplib
from contextlib import nullcontext
from datetime import timedelta

import pytest
from pydantic import SecretStr
from sqlalchemy import Engine, delete
from sqlmodel import Session

from app.core import email
from app.core.config import settings
from app.core.email import EmailError, OutgoingEmail, send_email
from app.core.models import utcnow
from app.modules.email.messages import invite_email, verification_code_email
from app.modules.email.model import EmailOutbox
from app.modules.email.outbox import MAX_ATTEMPTS, RETRY_DELAYS, deliver, queue_email

MESSAGE = OutgoingEmail(to="ada@example.com", subject="Hello", text="Hi Ada", html="<p>Hi Ada</p>")


def factory(db_session: Session):  # type: ignore[no-untyped-def]
    return lambda: nullcontext(db_session)


def test_queued_message_is_sent_once(db_session: Session) -> None:
    outbox_id = queue_email(db_session, MESSAGE)
    db_session.commit()
    assert deliver(factory(db_session)) == 1
    assert list(email.console_messages) == [MESSAGE]
    row = db_session.get(EmailOutbox, outbox_id)
    assert row is not None and row.sent_at is not None and row.attempts == 0
    assert deliver(factory(db_session)) == 0  # nothing left
    assert len(email.console_messages) == 1


def test_failures_back_off_then_give_up(db_session: Session) -> None:
    outbox_id = queue_email(db_session, MESSAGE)
    db_session.commit()

    def failing(_: OutgoingEmail) -> None:
        raise EmailError("SMTPServerDisconnected: down")

    for attempt in range(1, MAX_ATTEMPTS + 1):
        before = utcnow()
        assert deliver(factory(db_session), send=failing) == 0
        row = db_session.get(EmailOutbox, outbox_id)
        assert row is not None and row.attempts == attempt and row.last_error == "SMTPServerDisconnected: down"
        if attempt < MAX_ATTEMPTS:
            assert row.failed_at is None
            assert before + RETRY_DELAYS[attempt - 1] <= row.next_attempt_at
            # Not due yet: not tried again.
            assert deliver(factory(db_session), send=failing) == 0
            assert db_session.get(EmailOutbox, outbox_id).attempts == attempt  # type: ignore[union-attr]
            row.next_attempt_at = utcnow() - timedelta(seconds=1)
            db_session.add(row)
            db_session.commit()
        else:
            assert row.failed_at is not None
    assert deliver(factory(db_session)) == 0  # given up: never sent
    assert len(email.console_messages) == 0


def test_unexpected_error_is_a_failed_attempt_and_others_still_go(db_session: Session) -> None:
    bad = queue_email(db_session, OutgoingEmail(to="bad@example.com", subject="x", text="x"))
    good = queue_email(db_session, MESSAGE)
    db_session.commit()

    def flaky(message: OutgoingEmail) -> None:
        if message.to == "bad@example.com":
            raise RuntimeError("boom")
        send_email(message)

    assert deliver(factory(db_session), send=flaky) == 1
    assert db_session.get(EmailOutbox, bad).attempts == 1  # type: ignore[union-attr]
    assert db_session.get(EmailOutbox, good).sent_at is not None  # type: ignore[union-attr]


def test_concurrent_senders_skip_a_claimed_message(engine: Engine) -> None:
    """A message being sent by one worker (row locked) is skipped by another."""
    with Session(engine) as session:
        outbox_id = queue_email(session, MESSAGE)
        session.commit()
    try:
        with Session(engine) as holder:
            holder.get(EmailOutbox, outbox_id, with_for_update=True)  # worker A is sending it
            assert deliver(lambda: Session(engine), outbox_id) == 0  # worker B skips it
            assert len(email.console_messages) == 0
        assert deliver(lambda: Session(engine), outbox_id) == 1  # released: sent once
        assert deliver(lambda: Session(engine), outbox_id) == 0
        assert len(email.console_messages) == 1
    finally:
        with Session(engine) as session:
            session.execute(delete(EmailOutbox).where(EmailOutbox.id == outbox_id))  # type: ignore[arg-type]
            session.commit()


class FakeSMTP:
    instances: list["FakeSMTP"] = []

    def __init__(self, host: str, port: int, timeout: float, **kwargs: object) -> None:
        self.host, self.port, self.calls = host, port, []  # type: ignore[var-annotated]
        FakeSMTP.instances.append(self)

    def __enter__(self) -> "FakeSMTP":
        return self

    def __exit__(self, *args: object) -> None:
        self.calls.append("quit")

    def starttls(self, context: object) -> None:
        self.calls.append("starttls")

    def login(self, user: str, password: str) -> None:
        self.calls.append(("login", user, password))

    def send_message(self, message: object) -> None:
        self.calls.append(("send", message))


@pytest.fixture
def smtp_settings(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    FakeSMTP.instances = []
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    return settings.model_copy(
        update={
            "EMAIL_BACKEND": "smtp",
            "SMTP_HOST": "smtp.example.com",
            "SMTP_PORT": 587,
            "SMTP_SECURITY": "starttls",
            "SMTP_USERNAME": "mailer",
            "SMTP_PASSWORD": SecretStr("s3cret"),
            "EMAIL_FROM": "Lattice <no-reply@example.com>",
        }
    )


def test_smtp_backend_uses_starttls_and_login(smtp_settings) -> None:  # type: ignore[no-untyped-def]
    send_email(MESSAGE, smtp_settings)
    (smtp,) = FakeSMTP.instances
    assert (smtp.host, smtp.port) == ("smtp.example.com", 587)
    assert smtp.calls[0] == "starttls" and smtp.calls[1] == ("login", "mailer", "s3cret")
    sent = smtp.calls[2][1]
    assert sent["To"] == "ada@example.com" and sent["From"] == "Lattice <no-reply@example.com>"
    assert sent.get_body(("plain",)).get_content().strip() == "Hi Ada"
    assert sent.get_body(("html",)).get_content().strip() == "<p>Hi Ada</p>"
    assert len(email.console_messages) == 0


def test_smtp_errors_become_email_errors(smtp_settings, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    def refuse(*args: object, **kwargs: object) -> None:
        raise ConnectionRefusedError("no server")

    monkeypatch.setattr(smtplib, "SMTP", refuse)
    with pytest.raises(EmailError, match="ConnectionRefusedError"):
        send_email(MESSAGE, smtp_settings)


def test_message_content_is_escaped() -> None:
    message = invite_email(
        "priya@example.com",
        inviter="<Aditya>",
        workspace="R&D <plans>",
        role="editor",
        url="https://app.example.com/invite/abc",
        expires_at=utcnow(),
    )
    assert message.subject == "<Aditya> invited you to “R&D <plans>”"
    assert "can edit" in message.text and "https://app.example.com/invite/abc" in message.text
    assert message.html is not None
    assert "&lt;Aditya&gt;" in message.html and "R&amp;D &lt;plans&gt;" in message.html
    assert "<Aditya>" not in message.html
    code = verification_code_email("ada@example.com", "123456", 15)
    assert code.subject == "Your Lattice code: 123456" and "15 minutes" in code.text
