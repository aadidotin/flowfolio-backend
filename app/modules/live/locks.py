"""Note locks (docs/Collaboration_Design.md §6.7): who is typing in a note.

A lock lasts 30 s and is renewed while its holder types; it lapses by itself,
so a crashed browser never blocks a note for long. The same person may take
over their own lock from another tab.
"""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, text
from sqlmodel import Session, col, select, update

from app.core.models import utcnow
from app.modules.live.events import notify
from app.modules.live.model import NoteLock
from app.modules.note.model import Note
from app.modules.topic.model import Topic
from app.modules.user.model import User

LOCK_SECONDS = 30
DISCONNECT_GRACE = timedelta(seconds=10)

_TAKE = text(f"""
    INSERT INTO note_locks (note_id, workspace_id, user_id, connection_id, expires_at)
    VALUES (:note_id, :workspace_id, :user_id, :connection_id, now() + interval '{LOCK_SECONDS} seconds')
    ON CONFLICT (note_id) DO UPDATE
       SET user_id = EXCLUDED.user_id, connection_id = EXCLUDED.connection_id, expires_at = EXCLUDED.expires_at
       WHERE note_locks.expires_at < now() OR note_locks.user_id = EXCLUDED.user_id
    RETURNING expires_at
""")


def note_in_workspace(session: Session, note_id: uuid.UUID, workspace_id: uuid.UUID) -> uuid.UUID | None:
    """The note's topic id, if the note belongs to the workspace."""
    statement = (
        select(Note.topic_id)
        .join(Topic, col(Topic.id) == col(Note.topic_id))
        .where(col(Note.id) == note_id, col(Topic.workspace_id) == workspace_id)
    )
    return session.exec(statement).first()


def take(
    session: Session, note_id: uuid.UUID, workspace_id: uuid.UUID, user_id: uuid.UUID, connection_id: uuid.UUID
) -> datetime | None:
    """Takes (or renews, or takes over from the same person) the lock; returns
    its expiry, or None if someone else holds it. Race-free: one statement."""
    row = session.execute(
        _TAKE,
        {"note_id": note_id, "workspace_id": workspace_id, "user_id": user_id, "connection_id": connection_id},
    ).first()
    return row[0] if row else None


def renew(session: Session, note_id: uuid.UUID, connection_id: uuid.UUID) -> datetime | None:
    """Pushes the expiry out, if this connection still holds the lock."""
    row = session.execute(
        update(NoteLock)
        .where(col(NoteLock.note_id) == note_id, col(NoteLock.connection_id) == connection_id)
        .values(expires_at=func.now() + timedelta(seconds=LOCK_SECONDS))
        .returning(col(NoteLock.expires_at))
    ).first()
    return row[0] if row else None


def release(session: Session, note_id: uuid.UUID, connection_id: uuid.UUID) -> bool:
    result = session.execute(
        delete(NoteLock).where(col(NoteLock.note_id) == note_id, col(NoteLock.connection_id) == connection_id)
    )
    return bool(result.rowcount)  # type: ignore[attr-defined]


def shorten_for_connection(session: Session, connection_id: uuid.UUID) -> list[NoteLock]:
    """A socket closed: its locks lapse after a short grace (saves still in
    flight from that tab must not be refused). Returns them, updated."""
    rows = session.exec(select(NoteLock).where(col(NoteLock.connection_id) == connection_id)).all()
    deadline = utcnow() + DISCONNECT_GRACE
    for lock in rows:
        lock.expires_at = min(lock.expires_at, deadline)
        session.add(lock)
    session.flush()
    return list(rows)


def release_for_member(session: Session, workspace_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """Someone left, was removed or became a viewer: their locks in the
    workspace go at once, and everyone is told (on commit)."""
    released = session.execute(
        delete(NoteLock)
        .where(col(NoteLock.workspace_id) == workspace_id, col(NoteLock.user_id) == user_id)
        .returning(col(NoteLock.note_id))
    ).all()
    for (note_id,) in released:
        topic_id = note_in_workspace(session, note_id, workspace_id)
        if topic_id is not None:
            notify(session, lock_message(workspace_id, note_id, topic_id, None))


def lock_message(
    workspace_id: uuid.UUID, note_id: uuid.UUID, topic_id: uuid.UUID, holder: dict[str, Any] | None
) -> dict[str, Any]:
    """The `lock` message everyone in the workspace gets (holder None: released)."""
    return {"w": str(workspace_id), "x": "lock", "note_id": str(note_id), "topic_id": str(topic_id), "holder": holder}


def active_holder(session: Session, note_id: uuid.UUID) -> tuple[NoteLock, str] | None:
    """The unexpired lock on the note and its holder's name."""
    statement = (
        select(NoteLock, User.full_name)
        .join(User, col(User.id) == col(NoteLock.user_id))
        .where(col(NoteLock.note_id) == note_id, col(NoteLock.expires_at) > func.now())
    )
    row = session.exec(statement).first()
    return (row[0], row[1]) if row else None


def active_in_workspace(session: Session, workspace_id: uuid.UUID) -> list[tuple[NoteLock, uuid.UUID]]:
    """Unexpired locks of the workspace with each note's topic id."""
    statement = (
        select(NoteLock, Note.topic_id)
        .join(Note, col(Note.id) == col(NoteLock.note_id))
        .where(col(NoteLock.workspace_id) == workspace_id, col(NoteLock.expires_at) > func.now())
    )
    return [(lock, topic_id) for lock, topic_id in session.exec(statement).all()]


def timestamp(value: datetime) -> str:
    """As the REST responses write times: UTC with a "Z"."""
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
