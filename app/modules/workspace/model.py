"""Workspaces: a user's knowledge collections.

Deleting a workspace deletes everything in it: tables added in later phases
(topics, relationships, notes, tags, members...) reference workspaces with ON
DELETE CASCADE. Who may open a workspace, and each person's star, archive and
"last opened", live in `workspace_members` (app/modules/member).
"""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, Column, Float
from sqlmodel import Field, SQLModel

from app.core.models import created_at_field, now_timestamp_field, updated_at_field


class Workspace(SQLModel, table=True):
    __tablename__ = "workspaces"  # type: ignore[assignment]

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    # The owner (also the `owner` member row; ownership never changes hands).
    owner_id: uuid.UUID = Field(foreign_key="users.id", ondelete="CASCADE", index=True)
    name: str = Field(max_length=100)
    description: str = Field(default="", max_length=1000)
    icon: str = Field(default="🗂️", max_length=32)
    # A palette token from the web-UI (validated by the API schemas, not the DB,
    # so new tokens need no migration).
    color: str = Field(default="blue", max_length=16)
    created_at: datetime = created_at_field()
    # Last change to the workspace's details or content. Set by the services:
    # starring, archiving and opening (per person) do not change it.
    updated_at: datetime = now_timestamp_field()


class WorkspaceViewport(SQLModel, table=True):
    """A user's last canvas view (pan and zoom) of a workspace.

    Per user so that, once workspaces are shared, each person keeps their own
    view. Presentation state only: saving it does not change the workspace's
    updated_at. Deleted with the workspace or the user.
    """

    __tablename__ = "workspace_viewports"  # type: ignore[assignment]
    __table_args__ = (CheckConstraint("zoom > 0", name="zoom_positive"),)

    workspace_id: uuid.UUID = Field(foreign_key="workspaces.id", ondelete="CASCADE", primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="users.id", ondelete="CASCADE", primary_key=True, index=True)
    x: float = Field(sa_column=Column(Float(precision=53), nullable=False))
    y: float = Field(sa_column=Column(Float(precision=53), nullable=False))
    zoom: float = Field(sa_column=Column(Float(precision=53), nullable=False))
    updated_at: datetime = updated_at_field()
