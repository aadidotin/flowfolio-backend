"""Attachment endpoints: a topic's attachments, uploads, items and downloads."""

import uuid
from collections.abc import Iterator
from typing import Annotated, BinaryIO, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile, status
from fastapi.responses import StreamingResponse

from app.modules.attachment.files import ALLOWED_DESCRIPTION, IMAGE_TYPES
from app.modules.attachment.v1.dependency import get_attachment_service
from app.modules.attachment.v1.schema import AttachmentCreate, AttachmentList, AttachmentRead, AttachmentUpdate
from app.modules.attachment.v1.service import AttachmentService
from app.modules.auth.v1.dependency import CurrentUser

Service = Annotated[AttachmentService, Depends(get_attachment_service)]

TOPIC_NOT_FOUND = {404: {"description": "Topic not found (or you are not a member of its workspace)"}}
NOT_FOUND = {404: {"description": "Attachment not found (or you are not a member of its workspace)"}}
CHUNK_SIZE = 64 * 1024

# Mounted at /topics
topic_attachments_router = APIRouter()
# Mounted at /attachments
router = APIRouter()


@topic_attachments_router.post(
    "/{topic_id}/attachments",
    status_code=status.HTTP_201_CREATED,
    response_model=AttachmentRead,
    responses=TOPIC_NOT_FOUND,
    summary="Add a link, an image/file by URL, or a code snippet",
)
def create_attachment(
    topic_id: uuid.UUID, payload: AttachmentCreate, user: CurrentUser, service: Service
) -> AttachmentRead:
    return service.create(user, topic_id, payload)


@topic_attachments_router.post(
    "/{topic_id}/attachments/upload",
    status_code=status.HTTP_201_CREATED,
    response_model=AttachmentRead,
    responses={
        **TOPIC_NOT_FOUND,
        413: {"description": "File larger than 25 MB"},
        415: {"description": f"Type not allowed (allowed: {ALLOWED_DESCRIPTION}); detected from the content"},
    },
    summary="Upload a file or image",
)
def upload_attachment(
    topic_id: uuid.UUID,
    user: CurrentUser,
    service: Service,
    file: Annotated[UploadFile, File(description=f"At most 25 MB. {ALLOWED_DESCRIPTION}")],
    title: Annotated[str | None, Form(max_length=200, description="Defaults to the file name")] = None,
    kind: Annotated[
        Literal["image", "file"] | None, Form(description="Defaults to image for PNG/JPEG/GIF/WebP, else file")
    ] = None,
) -> AttachmentRead:
    return service.upload(user, topic_id, file.file, file.filename, title, kind)


@topic_attachments_router.get(
    "/{topic_id}/attachments",
    response_model=AttachmentList,
    responses=TOPIC_NOT_FOUND,
    summary="List a topic's attachments (oldest first)",
)
def list_attachments(topic_id: uuid.UUID, user: CurrentUser, service: Service) -> AttachmentList:
    return service.list_for_topic(user, topic_id)


@router.get("/{attachment_id}", response_model=AttachmentRead, responses=NOT_FOUND, summary="Get an attachment")
def get_attachment(attachment_id: uuid.UUID, user: CurrentUser, service: Service) -> AttachmentRead:
    return service.get(user, attachment_id)


@router.patch(
    "/{attachment_id}",
    response_model=AttachmentRead,
    responses=NOT_FOUND,
    summary="Change an attachment's title or value",
)
def update_attachment(
    attachment_id: uuid.UUID, payload: AttachmentUpdate, user: CurrentUser, service: Service
) -> AttachmentRead:
    return service.update(user, attachment_id, payload)


@router.delete(
    "/{attachment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    responses=NOT_FOUND,
    summary="Delete an attachment (and its uploaded file)",
)
def delete_attachment(attachment_id: uuid.UUID, user: CurrentUser, service: Service) -> Response:
    service.delete(user, attachment_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _content_disposition(disposition: str, file_name: str) -> str:
    fallback = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in file_name)
    return f"{disposition}; filename=\"{fallback}\"; filename*=UTF-8''{quote(file_name, safe='')}"


def _chunks(stream: BinaryIO) -> Iterator[bytes]:
    with stream:
        while chunk := stream.read(CHUNK_SIZE):
            yield chunk


@router.get(
    "/{attachment_id}/download",
    response_class=StreamingResponse,
    responses={200: {"content": {"application/octet-stream": {}}}, **NOT_FOUND},
    summary="Download an uploaded file (images display inline)",
)
def download_attachment(attachment_id: uuid.UUID, user: CurrentUser, service: Service) -> StreamingResponse:
    attachment, stream = service.open_file(user, attachment_id)
    content_type = attachment.content_type or "application/octet-stream"
    inline = content_type in IMAGE_TYPES
    media_type = f"{content_type}; charset=utf-8" if content_type.startswith("text/") else content_type
    headers = {
        "Content-Disposition": _content_disposition("inline" if inline else "attachment", attachment.file_name or "file"),
        "Content-Length": str(attachment.size_bytes or 0),
        # Never let the browser reinterpret or run the file.
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Cache-Control": "private, no-cache",
    }
    return StreamingResponse(_chunks(stream), media_type=media_type, headers=headers)
