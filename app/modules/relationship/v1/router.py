"""Relationship endpoints: workspace-scoped (create, list), topic-scoped (links
touching a topic) and item routes addressed by relationship ID."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.modules.auth.v1.dependency import CurrentUser
from app.modules.relationship.v1.dependency import get_relationship_service
from app.modules.relationship.v1.schema import (
    RelationshipCreate,
    RelationshipList,
    RelationshipRead,
    RelationshipUpdate,
)
from app.modules.relationship.v1.service import RelationshipService

Service = Annotated[RelationshipService, Depends(get_relationship_service)]

WORKSPACE_NOT_FOUND = {404: {"description": "Workspace not found (or you are not a member of its workspace)"}}
TOPIC_NOT_FOUND = {404: {"description": "Topic not found (or you are not a member of its workspace)"}}
NOT_FOUND = {404: {"description": "Relationship not found (or you are not a member of its workspace)"}}
DUPLICATE = {409: {"description": "Same type already joins these topics; data.existing_relationship_id"}}

# Mounted at /workspaces
workspace_relationships_router = APIRouter()
# Mounted at /topics
topic_relationships_router = APIRouter()
# Mounted at /relationships
router = APIRouter()


@workspace_relationships_router.post(
    "/{workspace_id}/relationships",
    status_code=status.HTTP_201_CREATED,
    response_model=RelationshipRead,
    responses={**WORKSPACE_NOT_FOUND, **DUPLICATE},
    summary="Link two topics of a workspace",
)
def create_relationship(
    workspace_id: uuid.UUID, payload: RelationshipCreate, user: CurrentUser, service: Service
) -> RelationshipRead:
    return service.create(user, workspace_id, payload)


@workspace_relationships_router.get(
    "/{workspace_id}/relationships",
    response_model=RelationshipList,
    responses=WORKSPACE_NOT_FOUND,
    summary="List all relationships of a workspace",
)
def list_workspace_relationships(workspace_id: uuid.UUID, user: CurrentUser, service: Service) -> RelationshipList:
    return service.list_for_workspace(user, workspace_id)


@topic_relationships_router.get(
    "/{topic_id}/relationships",
    response_model=RelationshipList,
    responses=TOPIC_NOT_FOUND,
    summary="List the relationships touching a topic (as source or target)",
)
def list_topic_relationships(topic_id: uuid.UUID, user: CurrentUser, service: Service) -> RelationshipList:
    return service.list_for_topic(user, topic_id)


@router.get("/{relationship_id}", response_model=RelationshipRead, responses=NOT_FOUND, summary="Get a relationship")
def get_relationship(relationship_id: uuid.UUID, user: CurrentUser, service: Service) -> RelationshipRead:
    return service.get(user, relationship_id)


@router.patch(
    "/{relationship_id}",
    response_model=RelationshipRead,
    responses={**NOT_FOUND, **DUPLICATE},
    summary="Update a relationship (including re-pointing its endpoints)",
)
def update_relationship(
    relationship_id: uuid.UUID, payload: RelationshipUpdate, user: CurrentUser, service: Service
) -> RelationshipRead:
    return service.update(user, relationship_id, payload)


@router.delete(
    "/{relationship_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    responses=NOT_FOUND,
    summary="Delete a relationship",
)
def delete_relationship(relationship_id: uuid.UUID, user: CurrentUser, service: Service) -> Response:
    service.delete(user, relationship_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
