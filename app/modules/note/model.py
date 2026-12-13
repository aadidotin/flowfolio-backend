"""Notes: rich-text documents attached to a topic (a topic can have many).

`content` is the TipTap editor's JSON document (canonical); `content_text` is a
plain-text copy derived by the server on every save, for search. Notes are
deleted with their topic (ON DELETE CASCADE), including by subtree deletion.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Column, Index, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.core.models import created_at_field, now_timestamp_field


class Note(SQLModel, table=True):
    __tablename__ = "notes"  # type: ignore[assignment]
    __table_args__ = (
        # Search (pg_trgm): speeds up case-insensitive regex/substring matching.
        Index("ix_notes_title_trgm", "title", postgresql_using="gin", postgresql_ops={"title": "gin_trgm_ops"}),
        Index(
            "ix_notes_content_text_trgm",
            "content_text",
            postgresql_using="gin",
            postgresql_ops={"content_text": "gin_trgm_ops"},
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    topic_id: uuid.UUID = Field(foreign_key="topics.id", ondelete="CASCADE", index=True)
    title: str = Field(default="", max_length=200)
    content: dict[str, Any] = Field(sa_column=Column(JSONB, nullable=False))
    content_format: str = Field(default="tiptap", max_length=32)
    content_text: str = Field(default="", sa_column=Column(Text, nullable=False))
    # +1 on every title/content change; a save based on an older version is refused.
    version: int = Field(default=1, sa_column_kwargs={"server_default": "1"})
    created_at: datetime = created_at_field()
    updated_at: datetime = now_timestamp_field()
    # Who made the last change; null once they are deleted.
    updated_by: uuid.UUID | None = Field(default=None, foreign_key="users.id", ondelete="SET NULL", index=True)
