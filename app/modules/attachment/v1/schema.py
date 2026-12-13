import uuid
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationInfo, field_validator

from app.modules.attachment.model import Attachment

AttachmentKind = Literal["link", "image", "file", "code"]
MAX_URL_LENGTH = 2048
MAX_CODE_LENGTH = 100_000

AttachmentTitle = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=200),
    Field(description="Up to 200 characters; may be empty"),
]
AttachmentValue = Annotated[
    str,
    StringConstraints(max_length=MAX_CODE_LENGTH),
    Field(description="An http(s) URL for link/image/file; the source text for code"),
]


def check_value(kind: str, value: str) -> str:
    """The value for an attachment of `kind`, or ValueError."""
    if kind == "code":
        if not value.strip():
            raise ValueError("Code cannot be empty")
        return value
    url = value.strip()
    if len(url) > MAX_URL_LENGTH:
        raise ValueError(f"URL must be at most {MAX_URL_LENGTH} characters")
    if any(c.isspace() or not c.isprintable() for c in url):
        raise ValueError("URL must not contain spaces or control characters")
    parts = urlsplit(url)
    # Only web URLs: javascript:, data: and the like could run in the browser.
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        raise ValueError("Must be an http:// or https:// URL")
    return url


class AttachmentCreate(BaseModel):
    """A link, an image or file by URL, or a code snippet. Files are uploaded
    with POST /topics/{topic_id}/attachments/upload instead."""

    model_config = ConfigDict(extra="forbid")

    kind: AttachmentKind
    title: AttachmentTitle = ""
    value: AttachmentValue

    @field_validator("value")
    @classmethod
    def _value_matches_kind(cls, value: str, info: ValidationInfo) -> str:
        kind = info.data.get("kind")
        return check_value(kind, value) if kind else value


class AttachmentUpdate(BaseModel):
    """Partial update: omitted fields are left unchanged; null is not allowed.
    The kind cannot change; an uploaded file has no value to change."""

    model_config = ConfigDict(extra="forbid")

    title: AttachmentTitle | None = None
    value: AttachmentValue | None = None

    @field_validator("title", "value")
    @classmethod
    def _not_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("Field cannot be null")
        return value


class AttachmentFile(BaseModel):
    name: str
    content_type: str
    size_bytes: int
    download_url: str = Field(description="Requires the Authorization header")


class AttachmentRead(BaseModel):
    id: uuid.UUID
    topic_id: uuid.UUID
    kind: AttachmentKind
    title: str
    value: str | None = Field(description="URL or code; null for an uploaded file")
    file: AttachmentFile | None = Field(description="Set for an uploaded image or file")
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_model(cls, attachment: Attachment) -> "AttachmentRead":
        file = None
        if attachment.storage_key is not None:
            file = AttachmentFile(
                name=attachment.file_name or "file",
                content_type=attachment.content_type or "application/octet-stream",
                size_bytes=attachment.size_bytes or 0,
                download_url=f"/api/v1/attachments/{attachment.id}/download",
            )
        return cls(
            id=attachment.id,
            topic_id=attachment.topic_id,
            kind=attachment.kind,  # type: ignore[arg-type]
            title=attachment.title,
            value=attachment.value,
            file=file,
            created_at=attachment.created_at,
            updated_at=attachment.updated_at,
        )


class AttachmentList(BaseModel):
    items: list[AttachmentRead]
    total: int
