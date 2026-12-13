import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, field_validator

from app.modules.workspace.v1.schema import ColorToken

MAX_TAGS_PER_TOPIC = 100


def normalise_tag_name(value: object) -> object:
    """Trim and collapse inner whitespace, as the web-UI does. Runs before the
    length checks, so "   " is rejected as empty rather than stored as ""."""
    return " ".join(value.split()) if isinstance(value, str) else value


TagName = Annotated[
    str,
    BeforeValidator(normalise_tag_name),
    StringConstraints(min_length=1, max_length=32),
    Field(description="1-32 characters; trimmed, inner whitespace collapsed; unique per workspace ignoring case"),
]


class TagCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: TagName
    color: ColorToken | None = Field(default=None, description="Omit to rotate through the palette")


class TagUpdate(BaseModel):
    """Partial update: omitted fields are left unchanged; null is not allowed."""

    model_config = ConfigDict(extra="forbid")

    name: TagName | None = None
    color: ColorToken | None = None

    @field_validator("name", "color")
    @classmethod
    def _not_null(cls, value: object) -> object:
        # Only runs for values actually sent, so this rejects an explicit null.
        if value is None:
            raise ValueError("Field cannot be null")
        return value


class TagRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    name: str
    color: ColorToken
    created_at: datetime
    updated_at: datetime


class TagList(BaseModel):
    items: list[TagRead]
    total: int


class TopicTagsReplace(BaseModel):
    """The topic's complete tag list, in display order."""

    model_config = ConfigDict(extra="forbid")

    tag_ids: list[uuid.UUID] = Field(max_length=MAX_TAGS_PER_TOPIC)

    @field_validator("tag_ids")
    @classmethod
    def _unique(cls, tag_ids: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(tag_ids)) != len(tag_ids):
            raise ValueError("Each tag may appear only once")
        return tag_ids
