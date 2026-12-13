"""Members and invites (docs/Collaboration_Design.md §5).

`workspace_router` is mounted under /workspaces; `invite_router` under /invites
(the invite link's own endpoints)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Response, status

from app.core.database import SessionFactory, get_session_factory
from app.modules.auth.v1.dependency import CurrentUser
from app.modules.email.outbox import send_soon
from app.modules.member.v1.dependency import get_member_service
from app.modules.member.v1.schema import InviteCreate, InviteCreated, InvitePreview, MemberList, MemberRead, MemberUpdate
from app.modules.member.v1.service import MemberService
from app.modules.workspace.v1.schema import WorkspaceRead

workspace_router = APIRouter()
invite_router = APIRouter()

Service = Annotated[MemberService, Depends(get_member_service)]
Sessions = Annotated[SessionFactory, Depends(get_session_factory)]

NOT_FOUND = {404: {"description": "Workspace (or member/invite) not found, or you aren't a member"}}
OWNER_ONLY = {403: {"description": "Only the owner can do this (`data.code` = role_required)"}}
FULL = {409: {"description": "`data.code` = workspace_full (`data.limit`: most people, owner included)"}}


@workspace_router.get(
    "/{workspace_id}/members",
    response_model=MemberList,
    responses=NOT_FOUND,
    summary="List the workspace's members (and, for the owner, its pending invites)",
)
def list_members(workspace_id: uuid.UUID, user: CurrentUser, service: Service) -> MemberList:
    return service.list_members(user, workspace_id)


@workspace_router.patch(
    "/{workspace_id}/members/{user_id}",
    response_model=MemberRead,
    responses={
        **NOT_FOUND,
        **OWNER_ONLY,
        409: {"description": "`data.code` = owner_role_fixed: the owner's role can't change"},
    },
    summary="Change a member's role (owner)",
)
def update_member(
    workspace_id: uuid.UUID, user_id: uuid.UUID, payload: MemberUpdate, user: CurrentUser, service: Service
) -> MemberRead:
    return service.update_role(user, workspace_id, user_id, payload)


@workspace_router.delete(
    "/{workspace_id}/members/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        **NOT_FOUND,
        **OWNER_ONLY,
        409: {"description": "`data.code` = owner_cannot_leave: the owner deletes the workspace instead"},
    },
    summary="Remove a member (owner), or leave (your own user id)",
    description="Also clears the person's folding and canvas view of this workspace.",
)
def remove_member(workspace_id: uuid.UUID, user_id: uuid.UUID, user: CurrentUser, service: Service) -> Response:
    service.remove(user, workspace_id, user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@workspace_router.post(
    "/{workspace_id}/invites",
    status_code=status.HTTP_201_CREATED,
    response_model=InviteCreated,
    responses={
        **NOT_FOUND,
        **OWNER_ONLY,
        409: {"description": "`data.code`: already_member, or workspace_full (pending invites count)"},
        422: {"description": "Invalid email, or your own address (field `email`)"},
        429: {"description": "Too many invites today; see the Retry-After header (seconds)"},
    },
    summary="Invite someone by email (owner)",
    description=(
        "Emails them a link. An open invite to the same address is replaced (its link stops working). "
        "`invite_url` is returned only here, so you can also share the link yourself."
    ),
)
def create_invite(
    workspace_id: uuid.UUID,
    payload: InviteCreate,
    user: CurrentUser,
    service: Service,
    background: BackgroundTasks,
    sessions: Sessions,
) -> InviteCreated:
    result = service.invite(user, workspace_id, payload)
    send_soon(background, sessions, service.queued_emails)
    return result


@workspace_router.post(
    "/{workspace_id}/invites/{invite_id}/resend",
    response_model=InviteCreated,
    responses={**NOT_FOUND, **OWNER_ONLY, **FULL, 429: {"description": "Too many invites today; see Retry-After"}},
    summary="Send an invite again (owner)",
    description="A new link and a new expiry; the old link stops working. The invite gets a new id.",
)
def resend_invite(
    workspace_id: uuid.UUID,
    invite_id: uuid.UUID,
    user: CurrentUser,
    service: Service,
    background: BackgroundTasks,
    sessions: Sessions,
) -> InviteCreated:
    result = service.resend(user, workspace_id, invite_id)
    send_soon(background, sessions, service.queued_emails)
    return result


@workspace_router.delete(
    "/{workspace_id}/invites/{invite_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={**NOT_FOUND, **OWNER_ONLY},
    summary="Cancel an invite (owner)",
)
def cancel_invite(workspace_id: uuid.UUID, invite_id: uuid.UUID, user: CurrentUser, service: Service) -> Response:
    service.cancel(user, workspace_id, invite_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@invite_router.get(
    "/{token}",
    response_model=InvitePreview,
    responses={404: {"description": "Unknown invite link"}},
    summary="What an invite link is for (no sign-in needed)",
)
def preview_invite(token: str, service: Service) -> InvitePreview:
    return service.preview(token)


@invite_router.post(
    "/{token}/accept",
    response_model=WorkspaceRead,
    responses={
        403: {"description": "`data.code` = invite_email_mismatch: signed in with another address"},
        404: {"description": "Unknown invite link"},
        409: {"description": "`data.code` = workspace_full"},
        410: {"description": "`data.code`: invite_expired, invite_revoked or invite_used"},
    },
    summary="Accept an invite and join the workspace",
    description="Accepting again once you are a member returns the workspace (200).",
)
def accept_invite(token: str, user: CurrentUser, service: Service) -> WorkspaceRead:
    return service.accept(user, token)
