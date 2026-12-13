"""Tags (per workspace) and their links to topics.

Integrity enforced by the database:
- tag names are unique per workspace, case-insensitively (unique index on
  (workspace_id, lower(name)));
- a topic can only carry tags of its own workspace (composite FKs on
  (topic_id, workspace_id) and (tag_id, workspace_id)).

A topic's tags keep the order they were added (`position`; relative order,
gaps allowed). Links are deleted with their topic or tag, and tags with their
workspace (ON DELETE CASCADE).
"""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, Index, UniqueConstraint, text
from sqlmodel import Field, SQLModel

from app.core.models import created_at_field, now_timestamp_field


class Tag(SQLModel, table=True):
    __tablename__ = "tags"  # type: ignore[assignment]
    __table_args__ = (
        # Target of the same-workspace FK from topic_tags.
        UniqueConstraint("id", "workspace_id", name="uq_tags_id_workspace_id"),
        Index("uq_tags_workspace_id_lower_name", "workspace_id", text("lower(name)"), unique=True),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    workspace_id: uuid.UUID = Field(foreign_key="workspaces.id", ondelete="CASCADE")
    # Trimmed, inner whitespace collapsed (by the schemas).
    name: str = Field(max_length=32)
    color: str = Field(max_length=16)
    created_at: datetime = created_at_field()
    updated_at: datetime = now_timestamp_field()


class TopicTag(SQLModel, table=True):
    __tablename__ = "topic_tags"  # type: ignore[assignment]
    __table_args__ = (
        ForeignKeyConstraint(
            ["topic_id", "workspace_id"],
            ["topics.id", "topics.workspace_id"],
            ondelete="CASCADE",
            name="fk_topic_tags_topic_same_workspace",
        ),
        ForeignKeyConstraint(
            ["tag_id", "workspace_id"],
            ["tags.id", "tags.workspace_id"],
            ondelete="CASCADE",
            name="fk_topic_tags_tag_same_workspace",
        ),
        CheckConstraint("position >= 0", name="position_non_negative"),
        Index("ix_topic_tags_tag_id", "tag_id"),
    )

    topic_id: uuid.UUID = Field(primary_key=True)
    tag_id: uuid.UUID = Field(primary_key=True)
    workspace_id: uuid.UUID
    position: int
    created_at: datetime = created_at_field()
