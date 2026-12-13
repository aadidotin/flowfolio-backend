from typing import Literal

from pydantic import BaseModel, Field

from app.modules.topic.v1.schema import TopicRead
from app.modules.workspace.v1.schema import WorkspaceRead

MatchField = Literal["title", "tag", "description", "note", "filter"]


class WorkspaceHit(BaseModel):
    workspace: WorkspaceRead
    score: float


class TopicHit(BaseModel):
    topic: TopicRead
    workspace: WorkspaceRead
    field: MatchField = Field(
        description="The weakest field any search term matched in (title > tag > description > note); "
        "'filter' when there was no query"
    )
    score: float
    snippet: str | None = Field(default=None, description="Text around the match, for description/note matches")
    note_title: str | None = Field(default=None, description="Title of the matching note, for note matches")


class SearchResults(BaseModel):
    terms: list[str] = Field(description="The query split into lower-case terms")
    workspaces: list[WorkspaceHit]
    topics: list[TopicHit]
