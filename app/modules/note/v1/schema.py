import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.modules.note.content import empty_document, validate_document

NoteTitle = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
TipTapDocument = Annotated[
    dict[str, Any],
    AfterValidator(validate_document),
    Field(
        description="TipTap editor JSON (editor.getJSON()): an object with type 'doc'. Max 1 MB, 100 levels deep.",
        examples=[{"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Hi"}]}]}],
    ),
]


class NoteCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: NoteTitle = ""
    content: TipTapDocument = Field(default_factory=empty_document)


class NoteUpdate(BaseModel):
    """Partial update: omitted fields are left unchanged; null is not allowed.

    `base_version` is the note's `version` the change was made on. If the note
    has changed since (someone else saved it), the save is refused with 409
    `note_conflict` instead of overwriting their text. Optional for older clients."""

    model_config = ConfigDict(extra="forbid")

    title: NoteTitle | None = None
    content: TipTapDocument | None = None
    base_version: int | None = Field(default=None, ge=1)

    @field_validator("title", "content", "base_version")
    @classmethod
    def _not_null(cls, value: object) -> object:
        # Only runs for values actually sent, so this rejects an explicit null.
        if value is None:
            raise ValueError("Field cannot be null")
        return value


class NoteRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    topic_id: uuid.UUID
    title: str
    content: dict[str, Any]
    content_format: Literal["tiptap"]
    content_text: str = Field(description="Plain text derived from content (read-only)")
    version: int = Field(description="Goes up by one on every title/content change; send it as base_version")
    created_at: datetime
    updated_at: datetime
    updated_by: uuid.UUID | None = Field(description="Who made the change at updated_at (null if unknown)")


class NoteList(BaseModel):
    items: list[NoteRead]
    total: int
