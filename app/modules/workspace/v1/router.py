import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.modules.auth.v1.dependency import CurrentUser
from app.modules.workspace.repository import WorkspaceScope, WorkspaceSort
from app.modules.workspace.v1.dependency import get_workspace_service
from app.modules.workspace.v1.schema import (
    ViewportRead,
    ViewportUpdate,
    WorkspaceCreate,
    WorkspaceCreated,
    WorkspaceDuplicate,
    WorkspacePage,
    WorkspaceRead,
    WorkspaceUpdate,
)
from app.modules.workspace.v1.service import WorkspaceService

router = APIRouter()

# Mounted at /workspaces under the "Canvas" tag.
canvas_router = APIRouter()

Service = Annotated[WorkspaceService, Depends(get_workspace_service)]

NOT_FOUND = {404: {"description": "Workspace not found (or you aren't a member)"}}
FORBIDDEN = {403: {"description": "Your role doesn't allow this (`data.code` = role_required, `data.role` = needed)"}}


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=WorkspaceCreated,
    summary="Create a workspace (and its root topic)",
)
def create_workspace(payload: WorkspaceCreate, user: CurrentUser, service: Service) -> WorkspaceCreated:
    return service.create(user, payload)


@router.get("", response_model=WorkspacePage, summary="List the workspaces you are a member of")
def list_workspaces(
    user: CurrentUser,
    service: Service,
    scope: Annotated[
        WorkspaceScope, Query(description="all; owned (you are the owner); shared (shared with you)")
    ] = "all",
    archived: Annotated[bool, Query(description="List ones you archived (true) or active ones (false)")] = False,
    starred: Annotated[bool | None, Query(description="Only ones you starred (true) or didn't (false)")] = None,
    opened: Annotated[bool | None, Query(description="Only ones you ever opened (true) or never did (false)")] = None,
    q: Annotated[str | None, Query(max_length=100, description="Case-insensitive search in name and description")] = None,
    sort: Annotated[
        WorkspaceSort,
        Query(description="updated/created/opened: newest first; name: A-Z. opened falls back to updated_at"),
    ] = "updated",
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    preview: Annotated[
        bool, Query(description="Add each workspace's topic positions (up to 300) for the card's mini map")
    ] = False,
) -> WorkspacePage:
    return service.list(
        user,
        scope=scope,
        archived=archived,
        starred=starred,
        opened=opened,
        query=q,
        sort=sort,
        limit=limit,
        offset=offset,
        preview=preview,
    )


@router.get("/{workspace_id}", response_model=WorkspaceRead, responses=NOT_FOUND, summary="Get a workspace")
def get_workspace(workspace_id: uuid.UUID, user: CurrentUser, service: Service) -> WorkspaceRead:
    return service.get(user, workspace_id)


@router.patch(
    "/{workspace_id}",
    response_model=WorkspaceRead,
    responses={**NOT_FOUND, **FORBIDDEN},
    summary="Update a workspace (name etc.: editor; star/archive for yourself: any member)",
)
def update_workspace(
    workspace_id: uuid.UUID, payload: WorkspaceUpdate, user: CurrentUser, service: Service
) -> WorkspaceRead:
    return service.update(user, workspace_id, payload)


@router.post(
    "/{workspace_id}/open",
    response_model=WorkspaceRead,
    responses=NOT_FOUND,
    summary="Record that the workspace was opened (for the Recent view)",
)
def open_workspace(workspace_id: uuid.UUID, user: CurrentUser, service: Service) -> WorkspaceRead:
    return service.mark_opened(user, workspace_id)


@router.post(
    "/{workspace_id}/duplicate",
    status_code=status.HTTP_201_CREATED,
    response_model=WorkspaceRead,
    responses={**NOT_FOUND, **FORBIDDEN, 422: {"description": "The workspace has more than 5000 topics"}},
    summary="Duplicate a workspace with all its content",
    description=(
        "Copies tags, topics, relationships, notes and attachments (uploaded files included), your "
        "canvas view and folding. The copy is yours alone (you are its owner); it is not starred, "
        "archived or opened. Needs editor rights. The body is optional."
    ),
)
def duplicate_workspace(
    workspace_id: uuid.UUID, user: CurrentUser, service: Service, payload: WorkspaceDuplicate | None = None
) -> WorkspaceRead:
    return service.duplicate(user, workspace_id, payload)


@router.delete(
    "/{workspace_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    responses={**NOT_FOUND, **FORBIDDEN},
    summary="Delete a workspace and everything in it (owner only)",
)
def delete_workspace(workspace_id: uuid.UUID, user: CurrentUser, service: Service) -> Response:
    service.delete(user, workspace_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@canvas_router.get(
    "/{workspace_id}/canvas/viewport",
    response_model=ViewportRead | None,
    responses=NOT_FOUND,
    summary="Get the current user's saved canvas view (null if none)",
)
def get_viewport(workspace_id: uuid.UUID, user: CurrentUser, service: Service) -> ViewportRead | None:
    return service.get_viewport(user, workspace_id)


@canvas_router.put(
    "/{workspace_id}/canvas/viewport",
    response_model=ViewportRead,
    responses=NOT_FOUND,
    summary="Save the current user's canvas view",
)
def save_viewport(
    workspace_id: uuid.UUID, payload: ViewportUpdate, user: CurrentUser, service: Service
) -> ViewportRead:
    return service.save_viewport(user, workspace_id, payload)
