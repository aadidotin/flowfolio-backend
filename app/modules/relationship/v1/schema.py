import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.modules.workspace.v1.schema import ColorToken

# The web-UI's fixed vocabulary (src/domain/relationship-ops.ts). "custom" is
# named by the link's label.
RelationshipType = Literal["related", "depends-on", "uses", "references", "prerequisite", "implements", "custom"]
Direction = Literal["forward", "backward", "both", "none"]
LineStyle = Literal["dashed", "dotted", "solid"]
Label = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]


class RelationshipCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_topic_id: uuid.UUID
    target_topic_id: uuid.UUID
    relationship_type: RelationshipType = "related"
    label: Label = ""
    direction: Direction = "forward"
    line_style: LineStyle = "dashed"
    color: ColorToken | None = None


class RelationshipUpdate(BaseModel):
    """Partial update. Omitted fields are unchanged; only `color` accepts null
    (to clear it). Changing an endpoint re-runs every creation check."""

    model_config = ConfigDict(extra="forbid")

    source_topic_id: uuid.UUID | None = None
    target_topic_id: uuid.UUID | None = None
    relationship_type: RelationshipType | None = None
    label: Label | None = None
    direction: Direction | None = None
    line_style: LineStyle | None = None
    color: ColorToken | None = None

    @field_validator(
        "source_topic_id", "target_topic_id", "relationship_type", "label", "direction", "line_style"
    )
    @classmethod
    def _not_null(cls, value: object) -> object:
        # Only runs for values actually sent, so this rejects an explicit null.
        if value is None:
            raise ValueError("Field cannot be null")
        return value


class RelationshipRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    source_topic_id: uuid.UUID
    target_topic_id: uuid.UUID
    relationship_type: RelationshipType
    label: str
    direction: Direction
    line_style: LineStyle
    color: ColorToken | None
    created_at: datetime
    updated_at: datetime


class RelationshipList(BaseModel):
    """All matching relationships (not paginated: the canvas needs the whole set)."""

    items: list[RelationshipRead]
    total: int = Field(description="Number of relationships returned")
