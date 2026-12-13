"""Periodic cleanup: `uv run python -m app.maintenance` (daily systemd timer).

- refresh tokens expired more than a day ago, and sessions left without tokens;
- brute-force counters older than a day;
- sign-ups whose code was never entered, PENDING_SIGNUP_HOURS after the last
  sign-up or resend (no account exists until the code is entered);
- invites expired or cancelled more than 30 days ago, and emails sent or given
  up on more than 30 days ago;
- live events older than LIVE_EVENT_RETENTION_HOURS, live connection rows not
  seen for an hour (a crashed worker's), and lapsed note locks;
- stored files with no attachment row, and abandoned `.part` files, older than
  an hour (younger files may belong to an upload that is still committing).

Prints a JSON summary. Safe to run at any time and repeatedly.
"""

import json
import logging
import time
from datetime import timedelta
from pathlib import Path

from sqlalchemy import delete, exists, or_
from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.models import utcnow
from app.modules.attachment.model import Attachment
from app.modules.auth.model import AuthAttempt, AuthSession, PendingSignup, RefreshToken
from app.modules.email.model import EmailOutbox
from app.modules.live.model import LiveConnection, LiveEvent, NoteLock
from app.modules.member.model import WorkspaceInvite

logger = logging.getLogger("app.maintenance")

TOKEN_GRACE = timedelta(days=1)
ATTEMPT_RETENTION = timedelta(days=1)
FILE_GRACE_SECONDS = 60 * 60
SHARING_RETENTION = timedelta(days=30)
STALE_CONNECTION = timedelta(hours=1)


def purge_auth_data(session: Session) -> dict[str, int]:
    now = utcnow()
    tokens = session.execute(
        delete(RefreshToken).where(col(RefreshToken.expires_at) < now - TOKEN_GRACE)
    ).rowcount
    # A session without refresh tokens can never be refreshed; its access tokens
    # (minutes long) are long expired once its last token expired a day ago.
    sessions = session.execute(
        delete(AuthSession).where(
            col(AuthSession.created_at) < now - TOKEN_GRACE,
            ~exists().where(col(RefreshToken.session_id) == col(AuthSession.id)),
        )
    ).rowcount
    attempts = session.execute(
        delete(AuthAttempt).where(col(AuthAttempt.created_at) < now - ATTEMPT_RETENTION)
    ).rowcount
    session.commit()
    return {"refresh_tokens": tokens, "auth_sessions": sessions, "auth_attempts": attempts}


def purge_pending_signups(session: Session) -> dict[str, int]:
    """Sign-ups whose code was never entered, once they expire
    (PENDING_SIGNUP_HOURS after the last sign-up or resend)."""
    removed = session.execute(delete(PendingSignup).where(col(PendingSignup.expires_at) < utcnow())).rowcount
    session.commit()
    return {"pending_signups": removed}


def purge_sharing_data(session: Session) -> dict[str, int]:
    cutoff = utcnow() - SHARING_RETENTION
    invites = session.execute(
        delete(WorkspaceInvite).where(
            or_(col(WorkspaceInvite.expires_at) < cutoff, col(WorkspaceInvite.revoked_at) < cutoff)
        )
    ).rowcount
    emails = session.execute(
        delete(EmailOutbox).where(or_(col(EmailOutbox.sent_at) < cutoff, col(EmailOutbox.failed_at) < cutoff))
    ).rowcount
    session.commit()
    return {"invites": invites, "emails": emails}


def purge_live_data(session: Session) -> dict[str, int]:
    """Old live events (a socket further behind than this reloads instead),
    connection rows left by a crashed worker, and lapsed note locks."""
    now = utcnow()
    events = session.execute(
        delete(LiveEvent).where(
            col(LiveEvent.created_at) < now - timedelta(hours=settings.LIVE_EVENT_RETENTION_HOURS)
        )
    ).rowcount
    connections = session.execute(
        delete(LiveConnection).where(col(LiveConnection.last_seen_at) < now - STALE_CONNECTION)
    ).rowcount
    note_locks = session.execute(delete(NoteLock).where(col(NoteLock.expires_at) < now)).rowcount
    session.commit()
    return {"live_events": events, "live_connections": connections, "note_locks": note_locks}


def purge_orphan_files(session: Session, root: Path, *, now: float | None = None) -> dict[str, int]:
    """Deletes old files under `root/attachments` that no attachment references."""
    directory = root / "attachments"
    if not directory.is_dir():
        return {"orphan_files": 0, "partial_files": 0}
    cutoff = (now if now is not None else time.time()) - FILE_GRACE_SECONDS
    known = {key for key in session.exec(select(Attachment.storage_key).where(col(Attachment.storage_key).is_not(None)))}
    orphans = partials = 0
    for path in directory.iterdir():
        if not path.is_file() or path.stat().st_mtime > cutoff:
            continue
        if path.name.endswith(".part"):
            path.unlink(missing_ok=True)
            partials += 1
        elif f"attachments/{path.name}" not in known:
            path.unlink(missing_ok=True)
            orphans += 1
    return {"orphan_files": orphans, "partial_files": partials}


def main() -> None:
    from app.core.database import engine
    from app.core.logging import configure_logging

    configure_logging(settings)
    with Session(engine) as session:
        summary = (
            purge_auth_data(session)
            | purge_pending_signups(session)
            | purge_sharing_data(session)
            | purge_live_data(session)
            # Last: files no attachment row points to any more.
            | purge_orphan_files(session, settings.UPLOAD_DIR)
        )
    logger.info("Maintenance done", extra={"removed": summary})
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
