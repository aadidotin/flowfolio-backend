"""Independent relationships: links between two topics of a workspace,
separate from the parent-child hierarchy.

Integrity enforced by the database:
- both endpoints are topics of the link's workspace (composite FKs on
  (topic_id, workspace_id) -> topics (id, workspace_id));
- a topic cannot link to itself;
- at most one link per unordered topic pair and type: A->B and B->A with the
  same type are duplicates (unique index on LEAST/GREATEST of the endpoints).

Deleting either endpoint topic (or a subtree containing it) deletes the link,
deliberately, via ON DELETE CASCADE. Moving a topic does not affect its links.
"""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, Index, text
from sqlmodel import Field, SQLModel

from app.core.models import created_at_field, now_timestamp_field


class Relationship(SQLModel, table=True):
    __tablename__ = "relationships"  # type: ignore[assignment]
    __table_args__ = (
        ForeignKeyConstraint(
            ["source_topic_id", "workspace_id"],
            ["topics.id", "topics.workspace_id"],
            ondelete="CASCADE",
            name="fk_relationships_source_topic_same_workspace",
        ),
        ForeignKeyConstraint(
            ["target_topic_id", "workspace_id"],
            ["topics.id", "topics.workspace_id"],
            ondelete="CASCADE",
            name="fk_relationships_target_topic_same_workspace",
        ),
        CheckConstraint("source_topic_id <> target_topic_id", name="not_self"),
        Index(
            "uq_relationships_topic_pair_type",
            # Column expressions (not string literals): order-independent pair.
            text("LEAST(source_topic_id, target_topic_id)"),
            text("GREATEST(source_topic_id, target_topic_id)"),
            "relationship_type",
            unique=True,
        ),
        Index("ix_relationships_source_topic_id", "source_topic_id"),
        Index("ix_relationships_target_topic_id", "target_topic_id"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    workspace_id: uuid.UUID = Field(foreign_key="workspaces.id", ondelete="CASCADE", index=True)
    source_topic_id: uuid.UUID
    target_topic_id: uuid.UUID
    # Validated against the web-UI's fixed list by the API schemas (not the DB),
    # so adding a type needs no migration.
    relationship_type: str = Field(default="related", max_length=32)
    label: str = Field(default="", max_length=100)
    direction: str = Field(default="forward", max_length=16)
    line_style: str = Field(default="dashed", max_length=16)
    color: str | None = Field(default=None, max_length=16)
    created_at: datetime = created_at_field()
    updated_at: datetime = now_timestamp_field()
