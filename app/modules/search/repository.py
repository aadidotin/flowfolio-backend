"""Search queries. Matching follows the web-UI: a term matches when it starts
a word (at the start of the text or after whitespace, - _ / . or "("),
ignoring case. Every term must match somewhere.

Topic scoring per term (the best field wins):
  title starts with the term 100, a title word 80, a tag 60, the description
  40, a note's title or text 25; plus up to 5 for topics edited in the last
  five weeks. Workspaces: name 2, description 1 per term.

The "which topics match term X" parts are uncorrelated sub-selects, so
PostgreSQL can answer them from the pg_trgm indexes; scoring then runs only
on topics that matched.
"""

import functools
import operator
import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import ColumnElement, and_, case, exists, func, literal, or_, true
from sqlalchemy.orm import aliased
from sqlmodel import Session, col, select

from app.modules.member.model import WorkspaceMember
from app.modules.note.model import Note
from app.modules.tag.model import Tag, TopicTag
from app.modules.topic.model import Topic
from app.modules.workspace.model import Workspace

WORD_START = "(^|[[:space:]_/.(-])"
RECENT = timedelta(days=7)
WEEK_SECONDS = 7 * 24 * 60 * 60
# Field ranks (worst field across terms labels the result).
FIELD_TITLE, FIELD_TAG, FIELD_DESCRIPTION, FIELD_NOTE, FIELD_FILTER = 0, 1, 2, 3, -1


def escape_term(term: str) -> str:
    """Escapes a term for a PostgreSQL regular expression: every character
    that is not a letter or digit is backslash-quoted (a literal in AREs)."""
    return "".join(c if c.isalnum() else "\\" + c for c in term)


def word_pattern(term: str) -> str:
    return WORD_START + escape_term(term)


def _matches(column: object, pattern: str) -> ColumnElement[bool]:
    return col(column).op("~*")(pattern)  # type: ignore[arg-type]


def _sum(parts: list[ColumnElement]) -> ColumnElement:  # type: ignore[type-arg]
    return functools.reduce(operator.add, parts)


@dataclass
class TopicFilters:
    workspace_id: uuid.UUID | None = None
    starred: bool = False
    has_notes: bool = False
    has_subtopics: bool = False
    recent: bool = False
    tag_names: tuple[str, ...] = ()


@dataclass
class NoteText:
    topic_id: uuid.UUID
    title: str
    text: str


def _member_of(workspace_id_column, user_id: uuid.UUID, member=WorkspaceMember) -> ColumnElement[bool]:  # type: ignore[no-untyped-def]
    """Join condition: `user_id` is a member of the workspace in `workspace_id_column`."""
    return and_(col(member.workspace_id) == col(workspace_id_column), col(member.user_id) == user_id)


class SearchRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def search_workspaces(
        self,
        user_id: uuid.UUID,
        terms: list[str],
        *,
        workspace_id: uuid.UUID | None,
        starred: bool,
        limit: int,
    ) -> list[tuple[Workspace, float]]:
        conditions: list[ColumnElement[bool]] = []
        if workspace_id is not None:
            conditions.append(col(Workspace.id) == workspace_id)
        if starred:
            conditions.append(col(WorkspaceMember.is_starred).is_(True))
        score: ColumnElement = literal(1)  # type: ignore[type-arg]
        if terms:
            parts = []
            for term in terms:
                pattern = word_pattern(term)
                in_name = _matches(Workspace.name, pattern)
                conditions.append(or_(in_name, _matches(Workspace.description, pattern)))
                parts.append(case((in_name, 2), else_=1))
            score = _sum(parts)
        statement = (
            select(Workspace, score.label("score"))
            .join(WorkspaceMember, _member_of(Workspace.id, user_id))
            .where(and_(true(), *conditions))
            .order_by(
                score.desc(), col(WorkspaceMember.is_archived), col(Workspace.updated_at).desc(), col(Workspace.id)
            )
            .limit(limit)
        )
        return [(workspace, float(value)) for workspace, value in self.session.exec(statement).all()]

    def search_topics(
        self, user_id: uuid.UUID, terms: list[str], filters: TopicFilters, *, limit: int
    ) -> list[tuple[Topic, Workspace, float, int]]:
        """[(topic, workspace, score, field rank)], best first, from the workspaces
        `user_id` is a member of (archived and starred: by that user)."""
        conditions: list[ColumnElement[bool]] = []
        if filters.workspace_id is not None:
            conditions.append(col(Topic.workspace_id) == filters.workspace_id)
        else:
            conditions.append(col(WorkspaceMember.is_archived).is_(False))
        if filters.starred:
            conditions.append(col(WorkspaceMember.is_starred).is_(True))
        if filters.recent:
            conditions.append(col(Topic.updated_at) >= func.now() - RECENT)
        if filters.has_notes:
            conditions.append(exists().where(col(Note.topic_id) == col(Topic.id)))
        if filters.has_subtopics:
            child = aliased(Topic)
            conditions.append(exists().where(col(child.parent_id) == col(Topic.id)))
        if filters.tag_names:
            conditions.append(
                exists().where(
                    col(TopicTag.topic_id) == col(Topic.id),
                    col(TopicTag.tag_id) == col(Tag.id),
                    func.lower(Tag.name).in_([name.lower() for name in filters.tag_names]),
                )
            )

        if terms:
            scores, ranks = [], []
            for term in terms:
                pattern = word_pattern(term)
                in_title = _matches(Topic.title, pattern)
                in_description = _matches(Topic.description, pattern)
                # Uncorrelated (aliases), member-scoped: index-friendly "topics matching this term".
                link, tag, tag_member = aliased(TopicTag), aliased(Tag), aliased(WorkspaceMember)
                tag_hits = (
                    select(link.topic_id)
                    .join(tag, col(tag.id) == col(link.tag_id))
                    .join(tag_member, _member_of(tag.workspace_id, user_id, tag_member))
                    .where(_matches(tag.name, pattern))
                )
                note, note_topic, note_member = aliased(Note), aliased(Topic), aliased(WorkspaceMember)
                note_hits = (
                    select(note.topic_id)
                    .join(note_topic, col(note_topic.id) == col(note.topic_id))
                    .join(note_member, _member_of(note_topic.workspace_id, user_id, note_member))
                    .where(or_(_matches(note.title, pattern), _matches(note.content_text, pattern)))
                )
                conditions.append(
                    or_(in_title, in_description, col(Topic.id).in_(tag_hits), col(Topic.id).in_(note_hits))
                )
                # Scoring (only evaluated for matching topics). Anything not in
                # title/tag/description matched through a note.
                in_tag = exists().where(
                    col(TopicTag.topic_id) == col(Topic.id),
                    col(TopicTag.tag_id) == col(Tag.id),
                    _matches(Tag.name, pattern),
                )
                scores.append(
                    case(
                        (_matches(Topic.title, "^" + escape_term(term)), 100),
                        (in_title, 80),
                        (in_tag, 60),
                        (in_description, 40),
                        else_=25,
                    )
                )
                ranks.append(
                    case(
                        (in_title, FIELD_TITLE),
                        (in_tag, FIELD_TAG),
                        (in_description, FIELD_DESCRIPTION),
                        else_=FIELD_NOTE,
                    )
                )
            age_weeks = func.extract("epoch", func.now() - col(Topic.updated_at)) / WEEK_SECONDS
            score = _sum(scores) + func.least(5, func.greatest(0, 5 - age_weeks))
            rank = func.greatest(*ranks) if len(ranks) > 1 else ranks[0]
        else:
            score, rank = literal(0.0), literal(FIELD_FILTER)

        statement = (
            select(Topic, Workspace, score.label("score"), rank.label("rank"))
            .join(Workspace, col(Workspace.id) == col(Topic.workspace_id))
            .join(WorkspaceMember, _member_of(Workspace.id, user_id))
            .where(and_(true(), *conditions))
            .order_by(score.desc(), col(Topic.updated_at).desc(), col(Topic.id))
            .limit(limit)
        )
        return [
            (topic, workspace, float(value), int(field))
            for topic, workspace, value, field in self.session.exec(statement).all()
        ]

    def tag_names_by_topic(self, topic_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[str]]:
        result: dict[uuid.UUID, list[str]] = {}
        if not topic_ids:
            return result
        statement = (
            select(TopicTag.topic_id, Tag.name)
            .join(Tag, col(Tag.id) == col(TopicTag.tag_id))
            .where(col(TopicTag.topic_id).in_(topic_ids))
            .order_by(col(TopicTag.topic_id), col(TopicTag.position))
        )
        for topic_id, name in self.session.exec(statement).all():
            result.setdefault(topic_id, []).append(name)
        return result

    def notes_matching(self, topic_ids: list[uuid.UUID], terms: list[str]) -> dict[uuid.UUID, list[NoteText]]:
        """Notes of these topics that match any term (oldest first), for snippets."""
        result: dict[uuid.UUID, list[NoteText]] = {}
        if not topic_ids or not terms:
            return result
        any_term = or_(
            *(
                or_(_matches(Note.title, word_pattern(t)), _matches(Note.content_text, word_pattern(t)))
                for t in terms
            )
        )
        statement = (
            select(Note.topic_id, Note.title, Note.content_text)
            .where(col(Note.topic_id).in_(topic_ids), any_term)
            .order_by(col(Note.topic_id), col(Note.created_at), col(Note.id))
        )
        for topic_id, title, text in self.session.exec(statement).all():
            result.setdefault(topic_id, []).append(NoteText(topic_id, title, text))
        return result
