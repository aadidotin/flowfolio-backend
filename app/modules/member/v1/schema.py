import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field

from app.modules.member.model import MAX_MEMBERS
from app.modules.user.v1.schema import normalise_email

MemberRole = Literal["owner", "editor", "viewer"]
GrantableRole = Literal["editor", "viewer"]
EmailStatus = Literal["queued", "sent", "failed"]
InviteStatus = Literal["pending", "expired", "revoked", "accepted", "full"]


class MemberRead(BaseModel):
    user_id: uuid.UUID
    full_name: str
    email: str
    role: MemberRole
    color: int = Field(description="The person's colour slot in this workspace (0-2; the owner is 0)")
    joined_at: datetime


class InviteRead(BaseModel):
    id: uuid.UUID
    email: str
    role: GrantableRole
    invited_by: uuid.UUID
    created_at: datetime
    expires_at: datetime
    email_status: EmailStatus = Field(description="failed: couldn't send; resend it or share the link yourself")


class MemberList(BaseModel):
    members: list[MemberRead]
    invites: list[InviteRead] = Field(description="Pending invites; only the owner sees them (empty for others)")
    limit: int = Field(default=MAX_MEMBERS, description="Most people in a workspace, the owner included")


class MemberUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: GrantableRole


class InviteCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Annotated[EmailStr, AfterValidator(normalise_email)]
    role: GrantableRole


class InviteCreated(BaseModel):
    invite: InviteRead
    invite_url: str = Field(
        description="The invite link. Returned only now (it is never stored); the owner can copy and share it"
    )


class InviteWorkspace(BaseModel):
    id: uuid.UUID
    name: str
    icon: str
    color: str


class InviteInviter(BaseModel):
    full_name: str


class InvitePreview(BaseModel):
    """What an invite link shows before signing in."""

    status: InviteStatus = Field(description="full: still pending, but the workspace has meanwhile filled up")
    email: str = Field(description="The only address that can accept it")
    role: GrantableRole
    workspace: InviteWorkspace
    invited_by: InviteInviter
