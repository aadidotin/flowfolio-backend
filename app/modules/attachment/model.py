"""Topic attachments: links, images, files and code snippets.

`value` holds the URL (link, image or file by URL) or the source text (code).
An uploaded image or file has no value; it has file metadata and a
`storage_key` instead. CHECK constraints keep each row in one of those shapes.
Attachments are deleted with their topic (ON DELETE CASCADE); the services
delete the stored files after the database change is committed.
"""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, Column, Text
from sqlmodel import Field, SQLModel

from app.core.models import created_at_field, now_timestamp_field

KINDS = ("link", "image", "file", "code")


class Attachment(SQLModel, table=True):
    __tablename__ = "attachments"  # type: ignore[assignment]
    __table_args__ = (
        CheckConstraint("kind IN ('link', 'image', 'file', 'code')", name="kind_valid"),
        # Exactly one of: a value, or an uploaded file.
        CheckConstraint("(value IS NULL) <> (storage_key IS NULL)", name="value_or_upload"),
        CheckConstraint(
            "(storage_key IS NULL) = (file_name IS NULL)"
            " AND (storage_key IS NULL) = (content_type IS NULL)"
            " AND (storage_key IS NULL) = (size_bytes IS NULL)",
            name="upload_fields_together",
        ),
        CheckConstraint("storage_key IS NULL OR kind IN ('image', 'file')", name="upload_kind"),
        CheckConstraint("size_bytes IS NULL OR size_bytes >= 0", name="size_non_negative"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    topic_id: uuid.UUID = Field(foreign_key="topics.id", ondelete="CASCADE", index=True)
    kind: str = Field(max_length=8)
    title: str = Field(default="", max_length=200)
    value: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    file_name: str | None = Field(default=None, max_length=255)
    content_type: str | None = Field(default=None, max_length=127)
    size_bytes: int | None = Field(default=None, sa_type=BigInteger)
    storage_key: str | None = Field(default=None, max_length=64, unique=True)
    created_at: datetime = created_at_field()
    updated_at: datetime = now_timestamp_field()
