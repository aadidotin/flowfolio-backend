from pydantic import BaseModel, Field

from app.modules.workspace.v1.schema import ColorToken


class TemplatePreviewTopic(BaseModel):
    """A topic card's place on the template's canvas, for the preview thumbnail."""

    key: int = Field(description="Index of the topic in this list")
    parent_key: int | None
    x: float
    y: float


class TemplateSummary(BaseModel):
    id: str = Field(description="Pass as template_id to POST /workspaces")
    name: str
    description: str
    icon: str
    color: ColorToken
    category: str
    topic_count: int
    relationship_count: int
    preview: list[TemplatePreviewTopic]


class TemplateList(BaseModel):
    items: list[TemplateSummary]
