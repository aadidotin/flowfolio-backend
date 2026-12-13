import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.modules.auth.v1.dependency import CurrentUser
from app.modules.search.v1.dependency import get_search_service
from app.modules.search.v1.schema import SearchResults
from app.modules.search.v1.service import SearchService

Service = Annotated[SearchService, Depends(get_search_service)]

# Mounted at /search
router = APIRouter()


@router.get(
    "",
    response_model=SearchResults,
    summary="Search workspaces and topics (titles, tags, descriptions, notes)",
    description=(
        "Every term must start a word somewhere (title, tag, description or a note). Topics are ranked "
        "title > tag > description > note, with a small boost for recent edits. Without `workspace_id`, "
        "topics of archived workspaces are left out. An empty `q` lists topics matching the filters, "
        "most recently edited first."
    ),
)
def search(
    user: CurrentUser,
    service: Service,
    q: Annotated[str, Query(max_length=200, description="Search terms, separated by spaces (at most 10)")] = "",
    workspace_id: Annotated[uuid.UUID | None, Query(description="Only this workspace")] = None,
    starred: Annotated[bool, Query(description="Only starred workspaces")] = False,
    has_notes: Annotated[bool, Query(description="Only topics with notes")] = False,
    has_subtopics: Annotated[bool, Query(description="Only topics with subtopics")] = False,
    recent: Annotated[bool, Query(description="Only topics edited in the last 7 days")] = False,
    tag: Annotated[
        list[str] | None, Query(max_length=20, description="Repeatable tag name (ignoring case); topics with ANY of them")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 60,
) -> SearchResults:
    return service.search(
        user,
        q,
        workspace_id=workspace_id,
        starred=starred,
        has_notes=has_notes,
        has_subtopics=has_subtopics,
        recent=recent,
        tag_names=tag,
        limit=limit,
    )
