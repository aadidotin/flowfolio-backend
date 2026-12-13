"""Tag endpoints: workspace tags, tag items, and a topic's tags."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.modules.auth.v1.dependency import CurrentUser
from app.modules.tag.v1.dependency import get_tag_service
from app.modules.tag.v1.schema import TagCreate, TagList, TagRead, TagUpdate, TopicTagsReplace
from app.modules.tag.v1.service import TagService

Service = Annotated[TagService, Depends(get_tag_service)]

WORKSPACE_NOT_FOUND = {404: {"description": "Workspace not found (or you are not a member of its workspace)"}}
TOPIC_NOT_FOUND = {404: {"description": "Topic or tag not found (or you are not a member of its workspace)"}}
NOT_FOUND = {404: {"description": "Tag not found (or you are not a member of its workspace)"}}

# Mounted at /workspaces
workspace_tags_router = APIRouter()
# Mounted at /topics
topic_tags_router = APIRouter()
# Mounted at /tags
router = APIRouter()


@workspace_tags_router.post(
    "/{workspace_id}/tags",
    status_code=status.HTTP_201_CREATED,
    response_model=TagRead,
    responses={200: {"model": TagRead, "description": "A tag with this name (ignoring case) already existed"}, **WORKSPACE_NOT_FOUND},
    summary="Find or create a tag by name",
)
def create_tag(
    workspace_id: uuid.UUID, payload: TagCreate, user: CurrentUser, service: Service, response: Response
) -> TagRead:
    tag, created = service.create(user, workspace_id, payload)
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return tag


@workspace_tags_router.get(
    "/{workspace_id}/tags",
    response_model=TagList,
    responses=WORKSPACE_NOT_FOUND,
    summary="List a workspace's tags (by name)",
)
def list_tags(workspace_id: uuid.UUID, user: CurrentUser, service: Service) -> TagList:
    return service.list_for_workspace(user, workspace_id)


@router.get(
    "",
    response_model=TagList,
    summary="List your tags across all active workspaces",
    description="Sorted by name. Tags are per workspace, so a name can appear once per workspace.",
)
def list_all_tags(user: CurrentUser, service: Service) -> TagList:
    return service.list_all(user)


@router.get("/{tag_id}", response_model=TagRead, responses=NOT_FOUND, summary="Get a tag")
def get_tag(tag_id: uuid.UUID, user: CurrentUser, service: Service) -> TagRead:
    return service.get(user, tag_id)


@router.patch(
    "/{tag_id}",
    response_model=TagRead,
    responses={**NOT_FOUND, 409: {"description": "Another tag already has this name; data.existing_tag_id"}},
    summary="Rename or recolor a tag",
)
def update_tag(tag_id: uuid.UUID, payload: TagUpdate, user: CurrentUser, service: Service) -> TagRead:
    return service.update(user, tag_id, payload)


@router.delete(
    "/{tag_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    responses=NOT_FOUND,
    summary="Delete a tag (removes it from every topic)",
)
def delete_tag(tag_id: uuid.UUID, user: CurrentUser, service: Service) -> Response:
    service.delete(user, tag_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@topic_tags_router.get(
    "/{topic_id}/tags",
    response_model=TagList,
    responses=TOPIC_NOT_FOUND,
    summary="List a topic's tags (in the order they were added)",
)
def list_topic_tags(topic_id: uuid.UUID, user: CurrentUser, service: Service) -> TagList:
    return service.list_for_topic(user, topic_id)


@topic_tags_router.put(
    "/{topic_id}/tags",
    response_model=TagList,
    responses=TOPIC_NOT_FOUND,
    summary="Replace a topic's tags (all-or-nothing, in the given order)",
)
def replace_topic_tags(
    topic_id: uuid.UUID, payload: TopicTagsReplace, user: CurrentUser, service: Service
) -> TagList:
    return service.replace_for_topic(user, topic_id, payload)


@topic_tags_router.post(
    "/{topic_id}/tags/{tag_id}",
    response_model=TagList,
    responses=TOPIC_NOT_FOUND,
    summary="Add a tag to a topic (no change if already present)",
)
def add_topic_tag(topic_id: uuid.UUID, tag_id: uuid.UUID, user: CurrentUser, service: Service) -> TagList:
    return service.add_to_topic(user, topic_id, tag_id)


@topic_tags_router.delete(
    "/{topic_id}/tags/{tag_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    responses=TOPIC_NOT_FOUND,
    summary="Remove a tag from a topic (no change if not present)",
)
def remove_topic_tag(topic_id: uuid.UUID, tag_id: uuid.UUID, user: CurrentUser, service: Service) -> Response:
    service.remove_from_topic(user, topic_id, tag_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
