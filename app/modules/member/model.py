"""Workspace membership and invites.

Every workspace has exactly one `owner` member (its creator; also kept in
`workspaces.owner_id`) and up to two more members, each an `editor` or a
`viewer`. Star, archive and "last opened" are per member: each person
organises their own list.

An invite is bound to one email address. Only the SHA-256 of its token is
stored; the raw token exists only in the invite link.
"""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, Column, Index, SmallInteger, String, UniqueConstraint, text
from sqlmodel import Field, SQLModel

from app.core.models import created_at_field, optional_timestamp_field, required_timestamp_field

MAX_MEMBERS = 3  # per workspace, the owner included


class WorkspaceMember(SQLModel, table=True):
    __tablename__ = "workspace_members"  # type: ignore[assignment]
    __table_args__ = (
        CheckConstraint("role IN ('owner', 'editor', 'viewer')", name="role_valid"),
        CheckConstraint(f"color >= 0 AND color < {MAX_MEMBERS}", name="color_valid"),
        UniqueConstraint("workspace_id", "color", name="uq_workspace_members_workspace_id_color"),
        Index("uq_workspace_members_one_owner", "workspace_id", unique=True, postgresql_where=text("role = 'owner'")),
        # "My workspaces" list (by user, active or archived); also serves lookups by user.
        Index("ix_workspace_members_user_id_is_archived", "user_id", "is_archived"),
    )

    workspace_id: uuid.UUID = Field(foreign_key="workspaces.id", ondelete="CASCADE", primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="users.id", ondelete="CASCADE", primary_key=True)
    role: str = Field(max_length=16)
    # The person's colour slot in this workspace (owner 0; lowest free slot on
    # joining). The web app maps slots to colours.
    color: int = Field(sa_column=Column(SmallInteger, nullable=False))
    is_starred: bool = Field(default=False)
    is_archived: bool = Field(default=False)  # hidden from this person's list
    last_opened_at: datetime | None = optional_timestamp_field()
    created_at: datetime = created_at_field()  # joined at


class WorkspaceInvite(SQLModel, table=True):
    __tablename__ = "workspace_invites"  # type: ignore[assignment]
    __table_args__ = (
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        CheckConstraint("role IN ('editor', 'viewer')", name="role_valid"),
        # One open invite per address and workspace. "Not expired" can't be part
        # of an index, so the service revokes an expired one before inviting again.
        Index(
            "uq_workspace_invites_open",
            "workspace_id",
            "email",
            unique=True,
            postgresql_where=text("accepted_at IS NULL AND revoked_at IS NULL"),
        ),
        # Daily cap per inviting user.
        Index("ix_workspace_invites_invited_by_created_at", "invited_by", "created_at"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    workspace_id: uuid.UUID = Field(foreign_key="workspaces.id", ondelete="CASCADE", index=True)
    email: str = Field(max_length=320)
    role: str = Field(max_length=16)
    token_hash: str = Field(sa_column=Column(String(64), nullable=False, unique=True))
    invited_by: uuid.UUID = Field(foreign_key="users.id", ondelete="CASCADE")
    created_at: datetime = created_at_field()
    expires_at: datetime = required_timestamp_field()
    accepted_at: datetime | None = optional_timestamp_field()
    revoked_at: datetime | None = optional_timestamp_field()
