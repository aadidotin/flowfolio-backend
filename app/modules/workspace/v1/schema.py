import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from typing_extensions import Self  # typing.Self needs Python 3.11

from app.modules.member.model import WorkspaceMember
from app.modules.workspace.model import Workspace

# Palette tokens defined by the web-UI (src/domain/types.ts ColorToken).
ColorToken = Literal["slate", "blue", "violet", "emerald", "amber", "rose", "cyan"]
RoleName = Literal["owner", "editor", "viewer"]

WorkspaceName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
Icon = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]


class WorkspaceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: WorkspaceName
    description: Description = ""
    icon: Icon = "🗂️"
    color: ColorToken = "blue"
    template_id: Annotated[str, StringConstraints(max_length=64)] | None = Field(
        default=None,
        description="Fill the workspace from this template (GET /templates) instead of a single root topic",
    )


class WorkspaceDuplicate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: WorkspaceName | None = Field(default=None, description='Defaults to the original name + " (copy)"')


class WorkspaceUpdate(BaseModel):
    """Partial update: omitted fields are left unchanged; null is not allowed.
    name, description, icon and color are shared (editor or owner); is_starred
    and is_archived are the caller's own (any member)."""

    model_config = ConfigDict(extra="forbid")

    name: WorkspaceName | None = None
    description: Description | None = None
    icon: Icon | None = None
    color: ColorToken | None = None
    is_starred: bool | None = None
    is_archived: bool | None = None

    @field_validator("*")
    @classmethod
    def _not_null(cls, value: object) -> object:
        # Only runs for values actually sent, so this rejects an explicit null.
        if value is None:
            raise ValueError("Field cannot be null")
        return value


class WorkspaceOwner(BaseModel):
    id: uuid.UUID
    full_name: str


SHARED_FIELDS = ("id", "name", "description", "icon", "color", "created_at", "updated_at")
PERSONAL_FIELDS = ("is_starred", "is_archived", "last_opened_at")


class WorkspaceRead(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    icon: str
    color: ColorToken
    is_starred: bool = Field(description="Starred by you")
    is_archived: bool = Field(description="Archived (hidden from your list) by you")
    last_opened_at: datetime | None = Field(description="When you last opened it")
    created_at: datetime
    updated_at: datetime
    topic_count: int = Field(description="Number of topics in the workspace")
    role: RoleName = Field(description="Your role in the workspace")
    owner: WorkspaceOwner
    member_count: int = Field(description="Members, the owner included (at most 3)")
    my_color: int = Field(description="Your colour slot in this workspace (0-2)")
    last_event_id: int | None = Field(
        description="Newest live event of the workspace when read (null: none yet); connect the socket with since = this"
    )

    @classmethod
    def from_model(
        cls,
        workspace: Workspace,
        member: WorkspaceMember,
        *,
        topic_count: int,
        owner_name: str,
        member_count: int,
        last_event_id: int | None = None,
        **extra: Any,
    ) -> Self:
        """The DTO for `workspace` as seen by `member`; `extra` fills a subclass's own fields."""
        return cls.model_validate(
            {
                **{name: getattr(workspace, name) for name in SHARED_FIELDS},
                **{name: getattr(member, name) for name in PERSONAL_FIELDS},
                "topic_count": topic_count,
                "role": member.role,
                "owner": {"id": workspace.owner_id, "full_name": owner_name},
                "member_count": member_count,
                "my_color": member.color,
                "last_event_id": last_event_id,
                **extra,
            }
        )


class WorkspacePreviewTopic(BaseModel):
    """A topic card's place on the canvas, for a workspace card's mini map."""

    id: uuid.UUID
    parent_id: uuid.UUID | None
    x: float
    y: float


class WorkspaceListItem(WorkspaceRead):
    preview: list[WorkspacePreviewTopic] | None = Field(
        default=None,
        description="Only with ?preview=true: up to 300 topics (top-level first, then left to right on the canvas)",
    )


class WorkspaceCreated(WorkspaceRead):
    """Create response: the workspace plus the root topic created with it."""

    root_topic_id: uuid.UUID


class WorkspacePage(BaseModel):
    items: list[WorkspaceListItem]
    total: int = Field(description="Number of workspaces matching the filters")
    limit: int
    offset: int


class ViewportUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    x: float = Field(allow_inf_nan=False, ge=-1e9, le=1e9)
    y: float = Field(allow_inf_nan=False, ge=-1e9, le=1e9)
    zoom: float = Field(allow_inf_nan=False, gt=0, le=10, description="Web-UI range is 0.15-2")


class ViewportRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    x: float
    y: float
    zoom: float
    updated_at: datetime
