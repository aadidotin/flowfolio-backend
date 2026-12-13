"""Sending email: plain SMTP (standard library only) or the console.

`EMAIL_BACKEND=console` (development, tests) logs each message instead of
sending it, including its text body, so codes and invite links can be read
from the server log. Production requires `smtp` (see config).

Services never call this directly: they queue messages in the outbox
(app/modules/email/outbox.py), which sends them and retries failures.
"""

import logging
import smtplib
import ssl
from collections import deque
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import make_msgid

from app.core.config import Settings, settings

logger = logging.getLogger("app.email")

# The console backend keeps the most recent messages here (tests read them).
console_messages: deque["OutgoingEmail"] = deque(maxlen=100)


@dataclass(frozen=True)
class OutgoingEmail:
    to: str
    subject: str
    text: str
    html: str | None = None


class EmailError(Exception):
    """The message could not be sent (the outbox retries it later)."""


def send_email(message: OutgoingEmail, config: Settings = settings) -> None:
    if config.EMAIL_BACKEND == "console":
        console_messages.append(message)
        logger.info("Email (console backend) to %s: %s\n%s", message.to, message.subject, message.text)
        return
    _send_smtp(message, config)


def _build(message: OutgoingEmail, config: Settings) -> EmailMessage:
    email = EmailMessage()
    email["From"] = config.EMAIL_FROM
    email["To"] = message.to
    email["Subject"] = message.subject
    email["Message-ID"] = make_msgid()
    email.set_content(message.text)
    if message.html is not None:
        email.add_alternative(message.html, subtype="html")
    return email


def _send_smtp(message: OutgoingEmail, config: Settings) -> None:
    email = _build(message, config)
    timeout = config.SMTP_TIMEOUT_SECONDS
    try:
        smtp: smtplib.SMTP
        if config.SMTP_SECURITY == "ssl":
            smtp = smtplib.SMTP_SSL(
                config.SMTP_HOST, config.SMTP_PORT, timeout=timeout, context=ssl.create_default_context()
            )
        else:
            smtp = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=timeout)
        with smtp:
            if config.SMTP_SECURITY == "starttls":
                smtp.starttls(context=ssl.create_default_context())
            if config.SMTP_USERNAME:
                smtp.login(config.SMTP_USERNAME, config.SMTP_PASSWORD.get_secret_value())
            smtp.send_message(email)
    except (smtplib.SMTPException, OSError) as exc:
        raise EmailError(f"{type(exc).__name__}: {exc}") from exc
