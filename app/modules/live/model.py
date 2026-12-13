"""Live collaboration tables (docs/Collaboration_Design.md §3.5-3.7).

- `live_events`: every saved change, in the same transaction as the change, so
  sockets can be told about it and a reconnecting tab can catch up. Kept for
  LIVE_EVENT_RETENTION_HOURS.
- `live_connections`: who has a workspace open right now (one row per socket),
  refreshed every 30 s by the worker holding the socket.
- `note_locks`: who is typing in a note. A lock lapses by itself at expires_at.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Column, Index, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.core.models import created_at_field, now_timestamp_field, required_timestamp_field


class LiveEvent(SQLModel, table=True):
    __tablename__ = "live_events"  # type: ignore[assignment]
    __table_args__ = (
        # "Events of this workspace after id N" (delivery and catch-up); also the FK's index.
        Index("ix_live_events_workspace_id_id", "workspace_id", "id"),
        Index("ix_live_events_created_at", "created_at"),  # retention purge
    )

    id: int | None = Field(default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True))
    workspace_id: uuid.UUID = Field(foreign_key="workspaces.id", ondelete="CASCADE")
    kind: str = Field(max_length=40)
    data: dict[str, Any] = Field(sa_column=Column(JSONB, nullable=False))
    # Who made the change and from which browser tab (X-Client-Id). No foreign
    # key: the history outlives the account it mentions.
    actor_user_id: uuid.UUID | None = None
    client_id: str | None = Field(default=None, sa_column=Column(String(64), nullable=True))
    created_at: datetime = created_at_field()


class LiveConnection(SQLModel, table=True):
    __tablename__ = "live_connections"  # type: ignore[assignment]

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    workspace_id: uuid.UUID = Field(foreign_key="workspaces.id", ondelete="CASCADE", index=True)
    user_id: uuid.UUID = Field(foreign_key="users.id", ondelete="CASCADE", index=True)
    client_id: str | None = Field(default=None, sa_column=Column(String(64), nullable=True))
    selected_topic_id: uuid.UUID | None = None  # no foreign key: a hint, may point at a deleted topic
    connected_at: datetime = created_at_field()
    last_seen_at: datetime = now_timestamp_field()


class NoteLock(SQLModel, table=True):
    __tablename__ = "note_locks"  # type: ignore[assignment]

    note_id: uuid.UUID = Field(foreign_key="notes.id", ondelete="CASCADE", primary_key=True)
    workspace_id: uuid.UUID = Field(foreign_key="workspaces.id", ondelete="CASCADE", index=True)
    user_id: uuid.UUID = Field(foreign_key="users.id", ondelete="CASCADE", index=True)
    # The socket that took it; no foreign key: the lock outlives its socket by a
    # short grace (a network blip mustn't hand the note to someone else).
    connection_id: uuid.UUID
    expires_at: datetime = required_timestamp_field()
