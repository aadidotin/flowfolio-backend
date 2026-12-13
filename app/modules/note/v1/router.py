"""Note endpoints: topic-scoped (create, list) and item routes by note ID."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.modules.auth.v1.dependency import CurrentUser
from app.modules.note.v1.dependency import get_note_service
from app.modules.note.v1.schema import NoteCreate, NoteList, NoteRead, NoteUpdate
from app.modules.note.v1.service import NoteService

Service = Annotated[NoteService, Depends(get_note_service)]

TOPIC_NOT_FOUND = {404: {"description": "Topic not found (or you are not a member of its workspace)"}}
NOT_FOUND = {404: {"description": "Note not found (or you are not a member of its workspace)"}}

# Mounted at /topics
topic_notes_router = APIRouter()
# Mounted at /notes
router = APIRouter()


@topic_notes_router.post(
    "/{topic_id}/notes",
    status_code=status.HTTP_201_CREATED,
    response_model=NoteRead,
    responses=TOPIC_NOT_FOUND,
    summary="Add a note to a topic",
)
def create_note(topic_id: uuid.UUID, payload: NoteCreate, user: CurrentUser, service: Service) -> NoteRead:
    return service.create(user, topic_id, payload)


@topic_notes_router.get(
    "/{topic_id}/notes",
    response_model=NoteList,
    responses=TOPIC_NOT_FOUND,
    summary="List a topic's notes (oldest first)",
)
def list_notes(topic_id: uuid.UUID, user: CurrentUser, service: Service) -> NoteList:
    return service.list_for_topic(user, topic_id)


@router.get("/{note_id}", response_model=NoteRead, responses=NOT_FOUND, summary="Get a note")
def get_note(note_id: uuid.UUID, user: CurrentUser, service: Service) -> NoteRead:
    return service.get(user, note_id)


@router.patch("/{note_id}", response_model=NoteRead, responses=NOT_FOUND, summary="Update a note")
def update_note(note_id: uuid.UUID, payload: NoteUpdate, user: CurrentUser, service: Service) -> NoteRead:
    return service.update(user, note_id, payload)


@router.delete(
    "/{note_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    responses=NOT_FOUND,
    summary="Delete a note",
)
def delete_note(note_id: uuid.UUID, user: CurrentUser, service: Service) -> Response:
    service.delete(user, note_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
