"""Topics: the items of a workspace, arranged in a parent-child hierarchy.

Hierarchy (`parent_id` + `sort_order`) is separate from independent
relationships (Phase 6) and from canvas presentation (`position_*`,
`direction`). Folding is per person (`topic_collapsed`).

Integrity enforced by the database:
- a topic's parent is in the same workspace (composite FK on
  (parent_id, workspace_id) -> (id, workspace_id));
- a topic is not its own parent;
- sort_order is non-negative;
- direction is NULL or one of left/right/up/down.
The service additionally prevents cycles and keeps sibling sort_order gap-free
(0..n-1 per parent).

Deletion is deliberate cascade: deleting a topic deletes its whole subtree (the
parent FK is ON DELETE CASCADE), and deleting a workspace deletes its topics.
"""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, Column, Float, ForeignKeyConstraint, Index, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.core.models import created_at_field, now_timestamp_field


class Topic(SQLModel, table=True):
    __tablename__ = "topics"  # type: ignore[assignment]
    __table_args__ = (
        # Target of the same-workspace parent FK below.
        UniqueConstraint("id", "workspace_id", name="uq_topics_id_workspace_id"),
        ForeignKeyConstraint(
            ["parent_id", "workspace_id"],
            ["topics.id", "topics.workspace_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("parent_id IS NULL OR parent_id <> id", name="not_own_parent"),
        CheckConstraint("sort_order >= 0", name="sort_order_non_negative"),
        CheckConstraint("direction IS NULL OR direction IN ('left', 'right', 'up', 'down')", name="direction"),
        Index("ix_topics_workspace_id_parent_id_sort_order", "workspace_id", "parent_id", "sort_order"),
        Index("ix_topics_parent_id", "parent_id"),
        # Search (pg_trgm): speeds up case-insensitive regex/substring matching.
        Index("ix_topics_title_trgm", "title", postgresql_using="gin", postgresql_ops={"title": "gin_trgm_ops"}),
        Index(
            "ix_topics_description_trgm",
            "description",
            postgresql_using="gin",
            postgresql_ops={"description": "gin_trgm_ops"},
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    workspace_id: uuid.UUID = Field(foreign_key="workspaces.id", ondelete="CASCADE")
    parent_id: uuid.UUID | None = Field(default=None)
    title: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=5000)
    icon: str | None = Field(default=None, max_length=32)
    color: str | None = Field(default=None, max_length=16)
    sort_order: int = Field(default=0)
    position_x: float = Field(default=0.0, sa_column=Column(Float(precision=53), nullable=False))
    position_y: float = Field(default=0.0, sa_column=Column(Float(precision=53), nullable=False))
    # Side of its parent the topic sits on in the mind map. NULL = not set,
    # which the client treats as "right" (how every map grew before).
    direction: str | None = Field(default=None, max_length=8)
    created_at: datetime = created_at_field()
    # Last change to the topic's content or place in the hierarchy. Set by the
    # service: position, direction and collapse changes deliberately do not
    # change it.
    updated_at: datetime = now_timestamp_field()
    # Who made that change (set together with updated_at); null once they are deleted.
    updated_by: uuid.UUID | None = Field(default=None, foreign_key="users.id", ondelete="SET NULL", index=True)


class TopicCollapsed(SQLModel, table=True):
    """A row means: this person has folded this topic (no row = unfolded).
    Folding is personal, like the canvas viewport."""

    __tablename__ = "topic_collapsed"  # type: ignore[assignment]

    user_id: uuid.UUID = Field(foreign_key="users.id", ondelete="CASCADE", primary_key=True)
    topic_id: uuid.UUID = Field(foreign_key="topics.id", ondelete="CASCADE", primary_key=True, index=True)
