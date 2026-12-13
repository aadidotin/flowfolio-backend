"""Note business rules. Any note change counts as editing its topic: the
topic's and the workspace's updated_at move forward (as in the web-UI), and the
topic records who made it. Reading needs viewer rights; changes need editor
rights. Saves carry the note's version, so concurrent editors never silently
overwrite each other (409 note_conflict), and a note someone else is typing in
(a live note lock) can't be changed (409 note_locked). Every change is
announced live (note.upserted / note.deleted; topic.upserted when the topic's
note count changes)."""

import uuid
from datetime import datetime

from sqlmodel import Session

from app.core.models import utcnow
from app.exceptions import ConflictError
from app.modules.live import locks
from app.modules.live.events import NOTE_DELETED, NOTE_UPSERTED, publish
from app.modules.member.access import Role, require
from app.modules.note.content import extract_text
from app.modules.note.model import Note
from app.modules.note.repository import NoteRepository
from app.modules.note.v1.schema import NoteCreate, NoteList, NoteRead, NoteUpdate
from app.modules.topic.model import Topic
from app.modules.topic.repository import TopicRepository
from app.modules.user.model import User
from app.modules.workspace.model import Workspace

NOTE_CONFLICT = "note_conflict"
NOTE_LOCKED = "note_locked"


class NoteService:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.notes = NoteRepository(session)
        self.topics = TopicRepository(session)

    def list_for_topic(self, user: User, topic_id: uuid.UUID) -> NoteList:
        topic = self._get_topic(user, topic_id, Role.viewer)
        notes = self.notes.list_for_topic(topic.id)
        return NoteList(items=[NoteRead.model_validate(n) for n in notes], total=len(notes))

    def get(self, user: User, note_id: uuid.UUID) -> NoteRead:
        return NoteRead.model_validate(self._get_note(user, note_id, Role.viewer))

    def create(self, user: User, topic_id: uuid.UUID, data: NoteCreate) -> NoteRead:
        topic = self._get_topic(user, topic_id, Role.editor)
        now = utcnow()
        note = Note(
            topic_id=topic.id,
            title=data.title,
            content=data.content,
            content_text=extract_text(data.content),
            created_at=now,
            updated_at=now,
            updated_by=user.id,
        )
        try:
            self.notes.add(note)
            self._touch(user, topic, now)
            result = NoteRead.model_validate(note)
            publish(self.session, topic.workspace_id, NOTE_UPSERTED, result, actor=user.id)
            self._publish_topic(user, topic)  # note count
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return result

    def update(self, user: User, note_id: uuid.UUID, data: NoteUpdate) -> NoteRead:
        try:
            # Locked: the version check and the version bump happen together.
            note = self._get_note(user, note_id, Role.editor, for_update=True)
            self._check_not_locked(user, note)
            sent = data.model_dump(exclude_unset=True)
            base_version = sent.pop("base_version", None)
            if base_version is not None and base_version != note.version:
                raise ConflictError(
                    "This note was changed by someone else meanwhile",
                    data={"code": NOTE_CONFLICT, "note": NoteRead.model_validate(note).model_dump(mode="json")},
                )
            changes = {field: value for field, value in sent.items() if getattr(note, field) != value}
            if changes:
                for field, value in changes.items():
                    setattr(note, field, value)
                if "content" in changes:
                    note.content_text = extract_text(note.content)
                now = utcnow()
                note.updated_at = now
                note.updated_by = user.id
                note.version += 1
                self.notes.save(note)
                topic = self._get_topic(user, note.topic_id, Role.editor)
                self._touch(user, topic, now)
                result = NoteRead.model_validate(note)
                publish(self.session, topic.workspace_id, NOTE_UPSERTED, result, actor=user.id)
            result = NoteRead.model_validate(note)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return result

    def delete(self, user: User, note_id: uuid.UUID) -> None:
        note = self._get_note(user, note_id, Role.editor)
        try:
            self._check_not_locked(user, note)
            topic = self._get_topic(user, note.topic_id, Role.editor)
            data = {"id": str(note.id), "topic_id": str(note.topic_id)}
            self.notes.delete(note)
            self._touch(user, topic, utcnow())
            publish(self.session, topic.workspace_id, NOTE_DELETED, data, actor=user.id)
            self._publish_topic(user, topic)  # note count
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise

    def _check_not_locked(self, user: User, note: Note) -> None:
        """Someone else is typing in this note (live lock): refuse, instead of
        overwriting what they are writing. Nobody holding a lock: allowed."""
        found = locks.active_holder(self.session, note.id)
        if found is not None and found[0].user_id != user.id:
            lock, name = found
            raise ConflictError(
                f"{name} is editing this note",
                data={
                    "code": NOTE_LOCKED,
                    "holder": {"user_id": str(lock.user_id), "full_name": name, "expires_at": locks.timestamp(lock.expires_at)},
                },
            )

    def _publish_topic(self, user: User, topic: Topic) -> None:
        from app.modules.topic.v1.service import publish_topics  # the topic service imports note schemas

        publish_topics(self.session, topic.workspace_id, [topic], user.id)

    def _get_topic(self, user: User, topic_id: uuid.UUID, needed: Role) -> Topic:
        return require(self.topics.get_accessible(topic_id, user.id), needed, "Topic")

    def _get_note(self, user: User, note_id: uuid.UUID, needed: Role, *, for_update: bool = False) -> Note:
        return require(self.notes.get_accessible(note_id, user.id, for_update=for_update), needed, "Note")

    def _touch(self, user: User, topic: Topic, now: datetime) -> None:
        """A note change edits its topic, and so its workspace."""
        topic.updated_at = now
        topic.updated_by = user.id
        self.topics.save(topic)
        workspace = self.session.get(Workspace, topic.workspace_id)
        if workspace is not None:
            workspace.updated_at = now
            self.session.add(workspace)
            self.session.flush()
