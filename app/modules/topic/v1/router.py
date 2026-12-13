"""Topic endpoints: collection routes nested under a workspace, item routes
addressed by topic ID, and the canvas position batch."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.modules.auth.v1.dependency import CurrentUser
from app.modules.topic.v1.dependency import get_topic_service
from app.modules.topic.v1.schema import (
    PositionBatch,
    TopicCopy,
    TopicCopyResult,
    TopicCreate,
    TopicList,
    TopicMove,
    TopicRead,
    TopicUpdate,
)
from app.modules.topic.v1.service import TopicService

Service = Annotated[TopicService, Depends(get_topic_service)]

WORKSPACE_NOT_FOUND = {404: {"description": "Workspace not found (or you are not a member of its workspace)"}}
TOPIC_NOT_FOUND = {404: {"description": "Topic not found (or you are not a member of its workspace)"}}

# Mounted at /workspaces
workspace_topics_router = APIRouter()

# Mounted at /topics
router = APIRouter()

# Mounted at /workspaces under the "Canvas" tag.
canvas_router = APIRouter()


@workspace_topics_router.post(
    "/{workspace_id}/topics",
    status_code=status.HTTP_201_CREATED,
    response_model=TopicRead,
    responses=WORKSPACE_NOT_FOUND,
    summary="Create a topic in a workspace",
)
def create_topic(workspace_id: uuid.UUID, payload: TopicCreate, user: CurrentUser, service: Service) -> TopicRead:
    return service.create(user, workspace_id, payload)


@workspace_topics_router.post(
    "/{workspace_id}/topics/copy",
    status_code=status.HTTP_201_CREATED,
    response_model=TopicCopyResult,
    responses=WORKSPACE_NOT_FOUND,
    summary="Copy topics (with subtopics, notes, attachments, tags and links) into a workspace",
    description=(
        "Paste and Duplicate. The source topics may be in another of your workspaces (all in one). "
        "Tags are matched by name in the target workspace, created if missing. Uploaded files are "
        "copied. All or nothing; at most 5000 topics including subtopics (422)."
    ),
)
def copy_topics(workspace_id: uuid.UUID, payload: TopicCopy, user: CurrentUser, service: Service) -> TopicCopyResult:
    return service.copy(user, workspace_id, payload)


@workspace_topics_router.get(
    "/{workspace_id}/topics",
    response_model=TopicList,
    responses=WORKSPACE_NOT_FOUND,
    summary="List all topics of a workspace (flat, with parent_id)",
)
def list_topics(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    service: Service,
    tag_id: Annotated[
        list[uuid.UUID] | None,
        Query(max_length=100, description="Repeatable. Only topics carrying ANY of these tags"),
    ] = None,
) -> TopicList:
    return service.list_for_workspace(user, workspace_id, tag_ids=tag_id)


@canvas_router.patch(
    "/{workspace_id}/canvas/positions",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    responses=WORKSPACE_NOT_FOUND,
    summary="Save many topic positions at once (all-or-nothing)",
)
def save_positions(workspace_id: uuid.UUID, payload: PositionBatch, user: CurrentUser, service: Service) -> Response:
    service.save_positions(user, workspace_id, payload)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{topic_id}", response_model=TopicRead, responses=TOPIC_NOT_FOUND, summary="Get a topic")
def get_topic(topic_id: uuid.UUID, user: CurrentUser, service: Service) -> TopicRead:
    return service.get(user, topic_id)


@router.patch(
    "/{topic_id}",
    response_model=TopicRead,
    responses=TOPIC_NOT_FOUND,
    summary="Update a topic's content, position or collapsed state",
)
def update_topic(topic_id: uuid.UUID, payload: TopicUpdate, user: CurrentUser, service: Service) -> TopicRead:
    return service.update(user, topic_id, payload)


@router.delete(
    "/{topic_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    responses=TOPIC_NOT_FOUND,
    summary="Delete a topic and its whole subtree",
)
def delete_topic(topic_id: uuid.UUID, user: CurrentUser, service: Service) -> Response:
    service.delete(user, topic_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{topic_id}/children",
    response_model=TopicList,
    responses=TOPIC_NOT_FOUND,
    summary="List a topic's direct children, in order",
)
def list_children(topic_id: uuid.UUID, user: CurrentUser, service: Service) -> TopicList:
    return service.list_children(user, topic_id)


@router.patch(
    "/{topic_id}/move",
    response_model=TopicRead,
    responses=TOPIC_NOT_FOUND,
    summary="Move a topic to a new parent and/or position among its siblings",
)
def move_topic(topic_id: uuid.UUID, payload: TopicMove, user: CurrentUser, service: Service) -> TopicRead:
    return service.move(user, topic_id, payload)
