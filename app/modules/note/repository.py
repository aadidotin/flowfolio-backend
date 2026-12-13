import uuid

from sqlalchemy import and_, func
from sqlmodel import Session, col, select

from app.modules.member.model import WorkspaceMember
from app.modules.note.model import Note
from app.modules.topic.model import Topic


class NoteRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_accessible(
        self, note_id: uuid.UUID, user_id: uuid.UUID, *, for_update: bool = False
    ) -> tuple[Note, str] | None:
        """The note and `user_id`'s role in its workspace (None: no such note, or not a member).
        for_update=True locks the note row (saves compare and bump its version)."""
        statement = (
            select(Note, WorkspaceMember.role)
            .join(Topic, col(Topic.id) == col(Note.topic_id))
            .join(
                WorkspaceMember,
                and_(col(WorkspaceMember.workspace_id) == col(Topic.workspace_id), col(WorkspaceMember.user_id) == user_id),
            )
            .where(Note.id == note_id)
        )
        if for_update:
            statement = statement.with_for_update(of=Note).execution_options(populate_existing=True)  # type: ignore[arg-type]
        row = self.session.exec(statement).first()
        return (row[0], row[1]) if row else None

    def list_for_topic(self, topic_id: uuid.UUID) -> list[Note]:
        statement = select(Note).where(Note.topic_id == topic_id).order_by(col(Note.created_at), col(Note.id))
        return list(self.session.exec(statement).all())

    def list_for_topics(self, topic_ids: list[uuid.UUID]) -> list[Note]:
        if not topic_ids:
            return []
        statement = (
            select(Note).where(col(Note.topic_id).in_(topic_ids)).order_by(col(Note.created_at), col(Note.id))
        )
        return list(self.session.exec(statement).all())

    def add_many(self, rows: list[Note]) -> None:
        """Inserts many rows with one flush (no refresh: callers set every value)."""
        self.session.add_all(rows)
        self.session.flush()

    def count_by_topic(self, topic_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
        """{topic_id: count} in one query (missing = 0)."""
        if not topic_ids:
            return {}
        statement = (
            select(Note.topic_id, func.count())
            .where(col(Note.topic_id).in_(topic_ids))
            .group_by(col(Note.topic_id))
        )
        return {topic_id: count for topic_id, count in self.session.exec(statement).all()}

    def add(self, note: Note) -> Note:
        self.session.add(note)
        self.session.flush()
        self.session.refresh(note)
        return note

    def save(self, note: Note) -> None:
        self.session.add(note)
        self.session.flush()

    def delete(self, note: Note) -> None:
        self.session.delete(note)
        self.session.flush()
