import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.modules.attachment.v1.schema import AttachmentRead
from app.modules.note.v1.schema import NoteRead
from app.modules.relationship.v1.schema import RelationshipRead
from app.modules.tag.v1.schema import TagRead
from app.modules.topic.model import Topic
from app.modules.workspace.v1.schema import ColorToken

Title = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
Description = Annotated[str, StringConstraints(max_length=5000)]
Icon = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]
Coordinate = Annotated[float, Field(allow_inf_nan=False, ge=-1e9, le=1e9)]
# Side of its parent a topic sits on in the mind map; null = not set ("right").
Direction = Literal["left", "right", "up", "down"]
SiblingIndex = Annotated[
    int, Field(ge=0, description="Position among the new siblings (0 = first). Omit, or exceed the count, to append.")
]


class TopicCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parent_id: uuid.UUID | None = Field(default=None, description="Omit or null for a top-level topic")
    index: SiblingIndex | None = None
    title: Title = ""
    description: Description = ""
    icon: Icon | None = None
    color: ColorToken | None = None
    position_x: Coordinate = 0.0
    position_y: Coordinate = 0.0
    is_collapsed: bool = Field(default=False, description="Folded for you (folding is per person)")
    direction: Direction | None = None


class TopicUpdate(BaseModel):
    """Partial update. Omitted fields are unchanged; `icon`, `color` and
    `direction` accept null (to clear them), other fields do not. Use /move to change the parent
    or order. `is_collapsed` is your own folding: a PATCH of only that field needs viewer rights,
    any other field editor rights."""

    model_config = ConfigDict(extra="forbid")

    title: Title | None = None
    description: Description | None = None
    icon: Icon | None = None
    color: ColorToken | None = None
    position_x: Coordinate | None = None
    position_y: Coordinate | None = None
    is_collapsed: bool | None = None
    direction: Direction | None = None

    @field_validator("title", "description", "position_x", "position_y", "is_collapsed")
    @classmethod
    def _not_null(cls, value: object) -> object:
        # Only runs for values actually sent, so this rejects an explicit null.
        if value is None:
            raise ValueError("Field cannot be null")
        return value


class TopicMove(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parent_id: uuid.UUID | None = Field(description="New parent; null to make it a top-level topic")
    index: SiblingIndex | None = None


class TopicRead(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    parent_id: uuid.UUID | None
    title: str
    description: str
    icon: str | None
    color: ColorToken | None
    sort_order: int
    position_x: float
    position_y: float
    is_collapsed: bool = Field(description="Folded for you (each person folds their own map)")
    direction: Direction | None = Field(description='Side of its parent; null = not set ("right")')
    tag_ids: list[uuid.UUID] = Field(description="The topic's tags, in the order they were added")
    note_count: int
    attachment_count: int
    created_at: datetime
    updated_at: datetime
    updated_by: uuid.UUID | None = Field(description="Who made the change at updated_at (null if unknown)")

    @classmethod
    def from_model(
        cls,
        topic: Topic,
        *,
        tag_ids: list[uuid.UUID],
        note_count: int,
        attachment_count: int,
        is_collapsed: bool,
    ) -> "TopicRead":
        values = {name: getattr(topic, name) for name in cls.model_fields if name not in DERIVED_FIELDS}
        return cls.model_validate(
            {
                **values,
                "tag_ids": tag_ids,
                "note_count": note_count,
                "attachment_count": attachment_count,
                "is_collapsed": is_collapsed,
            }
        )


DERIVED_FIELDS = frozenset({"tag_ids", "note_count", "attachment_count", "is_collapsed"})


class TopicList(BaseModel):
    """All matching topics (not paginated: the canvas needs the whole set)."""

    items: list[TopicRead]
    total: int


MAX_POSITION_BATCH = 5000


class TopicPosition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic_id: uuid.UUID
    position_x: Coordinate
    position_y: Coordinate


class PositionBatch(BaseModel):
    """Canvas positions to save together, e.g. after a drag or an auto-layout.
    All-or-nothing: if any topic is not in the workspace, nothing is saved."""

    model_config = ConfigDict(extra="forbid")

    positions: list[TopicPosition] = Field(min_length=1, max_length=MAX_POSITION_BATCH)

    @field_validator("positions")
    @classmethod
    def _unique_topics(cls, positions: list[TopicPosition]) -> list[TopicPosition]:
        ids = [p.topic_id for p in positions]
        if len(set(ids)) != len(ids):
            raise ValueError("Each topic_id may appear only once")
        return positions


# --- Copy (paste / duplicate) -------------------------------------------------------------

# Same as the copier's limit on topics copied (subtopics included).
MAX_COPY_SELECTION = 5000


class CanvasPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    x: Coordinate
    y: Coordinate


class TopicCopy(BaseModel):
    """Copies topics (with their subtopics, tags, notes, attachments and the
    relationships between copied topics) into this workspace. The source topics
    may be in another of your workspaces, but all in the same one."""

    model_config = ConfigDict(extra="forbid")

    source_topic_ids: list[uuid.UUID] = Field(
        min_length=1,
        max_length=MAX_COPY_SELECTION,
        description="Topics to copy, in order. A topic whose ancestor is also listed comes along with it.",
    )
    parent_id: uuid.UUID | None = Field(default=None, description="Parent for the copies; null for top-level topics")
    index: SiblingIndex | None = None
    position: CanvasPoint | None = Field(
        default=None,
        description="Where the first copied topic goes; the others keep their offsets. Omit to keep the original positions.",
    )
    title_suffix: Annotated[str, StringConstraints(max_length=50)] = Field(
        default="", description='Appended to each copied top-level title, e.g. " (copy)" for Duplicate'
    )

    @field_validator("source_topic_ids")
    @classmethod
    def _unique(cls, ids: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(ids)) != len(ids):
            raise ValueError("Topic ids must be unique")
        return ids


class TopicCopyResult(BaseModel):
    """Everything created by the copy. Siblings after `index` moved down by
    len(root_topic_ids); their new sort_order is not repeated here."""

    root_topic_ids: list[uuid.UUID] = Field(description="The copies of the top-most source topics, in order")
    topics: list[TopicRead]
    relationships: list[RelationshipRead]
    notes: list[NoteRead]
    attachments: list[AttachmentRead]
    tags_created: list[TagRead] = Field(description="Tags created in this workspace for the copies (another workspace only)")
    id_map: dict[uuid.UUID, uuid.UUID] = Field(
        description="Source id -> new id for every copied topic, relationship, note and attachment, "
        "and source tag id -> tag id used in this workspace"
    )
    skipped_attachment_ids: list[uuid.UUID] = Field(
        description="Source attachments not copied because their stored file is missing"
    )
