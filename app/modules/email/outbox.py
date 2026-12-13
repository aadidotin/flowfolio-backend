"""Queueing and delivering email through the `email_outbox` table.

- `queue_email` adds a message inside the caller's transaction.
- `send_soon` schedules delivery right after the response (FastAPI background task).
- `OutboxWorker` (one per worker process, started in the app lifespan) sends
  whatever is due every minute: retries, and messages whose quick send was lost.

Each message is claimed with SELECT … FOR UPDATE SKIP LOCKED and committed on
its own, so several workers never send the same message twice.
"""

import logging
import threading
import uuid
from collections.abc import Callable, Iterable
from datetime import timedelta

from fastapi import BackgroundTasks
from sqlmodel import Session, col, select

from app.core.database import SessionFactory
from app.core.email import EmailError, OutgoingEmail, send_email
from app.core.models import utcnow
from app.modules.email.model import EmailOutbox

logger = logging.getLogger("app.email")

# Wait after the 1st, 2nd, 3rd and 4th failure; the 5th failure gives up.
RETRY_DELAYS = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15), timedelta(minutes=60))
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1
MAX_ERROR_LENGTH = 500


def queue_email(session: Session, message: OutgoingEmail, *, invite_id: uuid.UUID | None = None) -> uuid.UUID:
    """Adds the message to the outbox (flush only: sent once the caller commits)."""
    row = EmailOutbox(
        to_address=message.to,
        subject=message.subject,
        text_body=message.text,
        html_body=message.html,
        invite_id=invite_id,
    )
    session.add(row)
    session.flush()
    return row.id


def deliver(
    session_factory: SessionFactory,
    outbox_id: uuid.UUID | None = None,
    *,
    limit: int = 100,
    send: Callable[[OutgoingEmail], None] = send_email,
) -> int:
    """Sends due messages (only `outbox_id` if given); returns how many were sent."""
    sent = 0
    for _ in range(limit):
        with session_factory() as session:
            now = utcnow()
            statement = select(EmailOutbox).where(
                col(EmailOutbox.sent_at).is_(None),
                col(EmailOutbox.failed_at).is_(None),
                col(EmailOutbox.next_attempt_at) <= now,
            )
            if outbox_id is not None:
                statement = statement.where(EmailOutbox.id == outbox_id)
            row = session.exec(
                statement.order_by(col(EmailOutbox.next_attempt_at)).limit(1).with_for_update(skip_locked=True)
            ).first()
            if row is None:
                break
            try:
                send(OutgoingEmail(to=row.to_address, subject=row.subject, text=row.text_body, html=row.html_body))
            except Exception as exc:  # anything: one bad message must not stop the others
                if not isinstance(exc, EmailError):
                    logger.exception("Unexpected error sending email %s", row.id)
                _record_failure(row, str(exc))
            else:
                row.sent_at = utcnow()
                row.last_error = None
                sent += 1
            session.add(row)
            session.commit()
        if outbox_id is not None:
            break
    return sent


def _record_failure(row: EmailOutbox, error: str) -> None:
    row.attempts += 1
    row.last_error = error[:MAX_ERROR_LENGTH]
    if row.attempts >= MAX_ATTEMPTS:
        row.failed_at = utcnow()
        logger.error("Gave up sending email %s after %s attempts: %s", row.id, row.attempts, row.last_error)
    else:
        row.next_attempt_at = utcnow() + RETRY_DELAYS[row.attempts - 1]
        logger.warning("Sending email %s failed (attempt %s), will retry: %s", row.id, row.attempts, row.last_error)


def send_soon(background: BackgroundTasks, session_factory: SessionFactory, outbox_ids: Iterable[uuid.UUID]) -> None:
    """Sends the given (committed) messages right after the response."""
    for outbox_id in outbox_ids:
        background.add_task(_deliver_quietly, session_factory, outbox_id)


def _deliver_quietly(session_factory: SessionFactory, outbox_id: uuid.UUID) -> None:
    try:
        deliver(session_factory, outbox_id)
    except Exception:  # the worker retries it; never fail the (finished) request
        logger.exception("Could not send email %s now; the outbox worker will retry", outbox_id)


class OutboxWorker:
    """Background thread delivering due outbox messages every `interval` seconds."""

    def __init__(self, session_factory: SessionFactory, interval: float = 60.0) -> None:
        self.session_factory = session_factory
        self.interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="email-outbox", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._thread.join(timeout)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                deliver(self.session_factory)
            except Exception:
                logger.exception("Email outbox run failed")
            self._stop.wait(self.interval)
