"""Search across the current user's workspaces, topics, tags and notes.

Ranking happens in SQL (see repository); snippets are built here, only for
the results returned, following the web-UI's rules.
"""

import re
import uuid

from sqlmodel import Session

from app.exceptions import UnprocessableError
from app.modules.search.repository import (
    FIELD_DESCRIPTION,
    FIELD_FILTER,
    FIELD_NOTE,
    FIELD_TAG,
    FIELD_TITLE,
    NoteText,
    SearchRepository,
    TopicFilters,
)
from app.modules.search.v1.schema import MatchField, SearchResults, TopicHit, WorkspaceHit
from app.modules.topic.model import Topic
from app.modules.topic.v1.service import read_topics
from app.modules.user.model import User
from app.modules.workspace.repository import WorkspaceRepository
from app.modules.workspace.v1.service import read_workspaces

MAX_TERMS = 10
FIELDS: dict[int, MatchField] = {
    FIELD_TITLE: "title",
    FIELD_TAG: "tag",
    FIELD_DESCRIPTION: "description",
    FIELD_NOTE: "note",
    FIELD_FILTER: "filter",
}


def split_terms(query: str) -> list[str]:
    return query.lower().split()


def word_index(text: str, term: str) -> int:
    """Where `term` starts a word in `text` (ignoring case), or -1."""
    lower = text.lower()
    if lower.startswith(term):
        return 0
    match = re.search(r"[\s\-_/.(]" + re.escape(term), lower)
    return match.start() + 1 if match else -1


def snippet_around(text: str, at: int, length: int) -> str:
    start = max(0, at - 36)
    end = min(len(text), at + length + 70)
    return f"{'…' if start > 0 else ''}{text[start:end].strip()}{'…' if end < len(text) else ''}"


def _one_line(text: str) -> str:
    return " ".join(text.split())


def build_snippet(
    topic: Topic, tag_names: list[str], notes: list[NoteText], terms: list[str]
) -> tuple[str | None, str | None]:
    """(snippet, note title) for the first term that matched only in the
    description, overridden by a term that matched only in a note."""
    snippet: str | None = None
    note_title: str | None = None
    description = _one_line(topic.description)
    for term in terms:
        if word_index(topic.title, term) >= 0 or any(word_index(name, term) >= 0 for name in tag_names):
            continue
        at = word_index(description, term)
        if at >= 0:
            snippet = snippet or snippet_around(description, at, len(term))
            continue
        for note in notes:
            full = _one_line(f"{note.title} {note.text}")
            at = word_index(full, term)
            if at >= 0:
                snippet = snippet_around(full, at, len(term))
                note_title = note.title or "Untitled note"
                break
    return snippet, note_title


class SearchService:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.search_repo = SearchRepository(session)
        self.workspaces = WorkspaceRepository(session)

    def search(
        self,
        user: User,
        query: str,
        *,
        workspace_id: uuid.UUID | None = None,
        starred: bool = False,
        has_notes: bool = False,
        has_subtopics: bool = False,
        recent: bool = False,
        tag_names: list[str] | None = None,
        limit: int = 60,
    ) -> SearchResults:
        terms = split_terms(query)
        if len(terms) > MAX_TERMS:
            raise UnprocessableError.for_field("q", f"Use at most {MAX_TERMS} search terms")
        filters = TopicFilters(
            workspace_id=workspace_id,
            starred=starred,
            has_notes=has_notes,
            has_subtopics=has_subtopics,
            recent=recent,
            tag_names=tuple(" ".join(n.split()) for n in tag_names or () if n.strip()),
        )
        workspaces = self.search_repo.search_workspaces(
            user.id, terms, workspace_id=workspace_id, starred=starred, limit=limit
        )
        rows = self.search_repo.search_topics(user.id, terms, filters, limit=limit)

        topic_reads = {t.id: t for t in read_topics(self.session, [topic for topic, *_ in rows], user.id)}
        found = {w.id: w for w, _ in workspaces} | {w.id: w for _, w, _, _ in rows}
        workspace_reads = {w.id: w for w in read_workspaces(self.session, user.id, list(found.values()))}
        needs_snippet = [topic.id for topic, _, _, rank in rows if rank in (FIELD_DESCRIPTION, FIELD_NOTE)]
        tag_names_by_topic = self.search_repo.tag_names_by_topic(needs_snippet)
        notes = self.search_repo.notes_matching(
            [topic.id for topic, _, _, rank in rows if rank == FIELD_NOTE], terms
        )

        hits = []
        for topic, workspace, score, rank in rows:
            snippet = note_title = None
            if rank in (FIELD_DESCRIPTION, FIELD_NOTE):
                snippet, note_title = build_snippet(
                    topic, tag_names_by_topic.get(topic.id, []), notes.get(topic.id, []), terms
                )
            hits.append(
                TopicHit(
                    topic=topic_reads[topic.id],
                    workspace=workspace_reads[workspace.id],
                    field=FIELDS[rank],
                    score=round(score, 3),
                    snippet=snippet,
                    note_title=note_title,
                )
            )
        return SearchResults(
            terms=terms,
            workspaces=[
                WorkspaceHit(workspace=workspace_reads[w.id], score=score)
                for w, score in workspaces
            ],
            topics=hits,
        )
