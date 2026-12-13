"""Topic business rules.

Every change to the hierarchy (create, move, delete) first locks the workspace
row, so concurrent changes to the same workspace run one after another and
sibling order stays gap-free (0..n-1 per parent).

Access: reading and folding (personal) need viewer rights in the workspace;
every other change needs editor rights (app/modules/member/access.py).

Timestamps:
- content edits (title, description, icon, color) and hierarchy changes bump
  the topic's and the workspace's updated_at, and record who made them
  (updated_by);
- position and direction (layout) changes bump only the workspace's (as the
  web-UI does for positions);
- folding is per person (topic_collapsed) and bumps neither.
"""

import uuid
from datetime import datetime

from sqlmodel import Session

from app.core.models import utcnow
from app.exceptions import NotFoundError, UnprocessableError
from app.modules.live.events import RESYNC, TOPIC_DELETED, TOPIC_UPSERTED, publish
from app.modules.member.access import Role, require
from app.core.storage import Storage
from app.modules.attachment.repository import AttachmentRepository
from app.modules.tag.repository import TagRepository
from app.modules.topic.model import Topic
from app.modules.topic.repository import TopicRepository
from app.modules.attachment.v1.schema import AttachmentRead
from app.modules.note.repository import NoteRepository
from app.modules.note.v1.schema import NoteRead
from app.modules.relationship.v1.schema import RelationshipRead
from app.modules.tag.v1.schema import TagRead
from app.modules.topic.copier import MAX_COPY_TOPICS, TopicCopier, subtrees, top_most
from app.modules.topic.v1.schema import (
    PositionBatch,
    TopicCopy,
    TopicCopyResult,
    TopicCreate,
    TopicList,
    TopicMove,
    TopicRead,
    TopicUpdate,
)
from app.modules.user.model import User
from app.modules.workspace.model import Workspace
from app.modules.workspace.repository import WorkspaceRepository

CONTENT_FIELDS = frozenset({"title", "description", "icon", "color"})
# Layout: bumps the workspace's updated_at but not the topic's.
LAYOUT_FIELDS = frozenset({"position_x", "position_y", "direction"})
SOURCE_NOT_FOUND = "Topic not found (all copied topics must come from one of your workspaces)"


def _renumber(siblings: list[Topic]) -> list[Topic]:
    """Sets sort_order to 0..n-1 in list order; returns the topics that changed."""
    changed = []
    for index, topic in enumerate(siblings):
        if topic.sort_order != index:
            topic.sort_order = index
            changed.append(topic)
    return changed


def _insert_at(siblings: list[Topic], topic: Topic, index: int | None) -> None:
    position = len(siblings) if index is None else min(index, len(siblings))
    siblings.insert(position, topic)


def read_topics(session: Session, topics: list[Topic], user_id: uuid.UUID) -> list[TopicRead]:
    """Topic DTOs as seen by `user_id` (their own folding), with tag ids and
    note/attachment counts: four queries for any number of topics. Shared by
    every endpoint that returns topics."""
    ids = [t.id for t in topics]
    tag_ids = TagRepository(session).tag_ids_by_topic(ids)
    notes = NoteRepository(session).count_by_topic(ids)
    attachments = AttachmentRepository(session).count_by_topic(ids)
    collapsed = TopicRepository(session).collapsed_ids(user_id, ids)
    return [
        TopicRead.from_model(
            t,
            tag_ids=tag_ids.get(t.id, []),
            note_count=notes.get(t.id, 0),
            attachment_count=attachments.get(t.id, 0),
            is_collapsed=t.id in collapsed,
        )
        for t in topics
    ]


def publish_topics(session: Session, workspace_id: uuid.UUID, topics: list[Topic], actor: uuid.UUID) -> None:
    """Announces the topics' current state (topic.upserted). Folding is left
    out: each person has their own. Call last, before the commit."""
    unique = list({t.id: t for t in topics}.values())
    if not unique:
        return
    items = [t.model_dump(mode="json", exclude={"is_collapsed"}) for t in read_topics(session, unique, actor)]
    publish(session, workspace_id, TOPIC_UPSERTED, {"items": items}, actor=actor)


class TopicService:
    def __init__(self, session: Session, storage: Storage | None = None) -> None:
        self.session = session
        self.topics = TopicRepository(session)
        self.workspaces = WorkspaceRepository(session)
        self.tags = TagRepository(session)
        self.attachments = AttachmentRepository(session)
        self.storage = storage

    # --- Queries -------------------------------------------------------------------------

    def list_for_workspace(
        self, user: User, workspace_id: uuid.UUID, *, tag_ids: list[uuid.UUID] | None = None
    ) -> TopicList:
        self._get_workspace(user, workspace_id, Role.viewer)
        topics = self.topics.list_for_workspace(workspace_id, tag_ids=tag_ids)
        return TopicList(items=self._read_many(user, topics), total=len(topics))

    def get(self, user: User, topic_id: uuid.UUID) -> TopicRead:
        return self._read(user, self._get_topic(user, topic_id, Role.viewer))

    def list_children(self, user: User, topic_id: uuid.UUID) -> TopicList:
        topic = self._get_topic(user, topic_id, Role.viewer)
        children = self.topics.list_children(topic.workspace_id, topic.id)
        return TopicList(items=self._read_many(user, children), total=len(children))

    # --- Hierarchy changes -------------------------------------------------------------------

    def create(self, user: User, workspace_id: uuid.UUID, data: TopicCreate) -> TopicRead:
        try:
            workspace = self._get_workspace(user, workspace_id, Role.editor, lock=True)
            if data.parent_id is not None and self.topics.get_in_workspace(data.parent_id, workspace.id) is None:
                raise UnprocessableError.for_field("parent_id", "Parent topic not found in this workspace")

            now = utcnow()
            topic = Topic(
                workspace_id=workspace.id,
                created_at=now,
                updated_at=now,
                updated_by=user.id,
                **data.model_dump(exclude={"index", "is_collapsed"}),
            )
            siblings = self.topics.list_children(workspace.id, data.parent_id)
            _insert_at(siblings, topic, data.index)
            moved = _renumber(siblings)
            self.topics.add(topic)
            self.topics.save(*siblings)
            if data.is_collapsed:  # folded for its creator only
                self.topics.set_collapsed(user.id, topic.id, True)
            self._touch(workspace, now)
            publish_topics(self.session, workspace.id, [topic, *moved], user.id)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        self.session.refresh(topic)
        return self._read(user, topic)

    def move(self, user: User, topic_id: uuid.UUID, data: TopicMove) -> TopicRead:
        try:
            workspace, topic = self._lock_topic(user, topic_id)
            new_parent_id = data.parent_id
            if new_parent_id is not None:
                if self.topics.get_in_workspace(new_parent_id, workspace.id) is None:
                    raise UnprocessableError.for_field("parent_id", "Parent topic not found in this workspace")
                # The new parent's lineage must not include the topic itself
                # (covers both self-parenting and moving under a descendant).
                if topic.id in self.topics.get_ancestor_ids(new_parent_id):
                    raise UnprocessableError.for_field(
                        "parent_id", "A topic cannot be moved under itself or one of its descendants"
                    )

            old_siblings = [t for t in self.topics.list_children(workspace.id, topic.parent_id) if t.id != topic.id]
            moved: list[Topic] = []
            if new_parent_id == topic.parent_id:
                new_siblings = old_siblings
            else:
                moved += _renumber(old_siblings)
                self.topics.save(*old_siblings)
                new_siblings = self.topics.list_children(workspace.id, new_parent_id)

            original = (topic.parent_id, topic.sort_order)
            topic.parent_id = new_parent_id
            _insert_at(new_siblings, topic, data.index)
            moved += _renumber(new_siblings)

            if (topic.parent_id, topic.sort_order) != original:
                now = utcnow()
                topic.updated_at = now
                topic.updated_by = user.id
                self.topics.save(topic, *new_siblings)
                self._touch(workspace, now)
                publish_topics(self.session, workspace.id, [topic, *moved], user.id)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        self.session.refresh(topic)
        return self._read(user, topic)

    def delete(self, user: User, topic_id: uuid.UUID) -> None:
        """Deletes the topic and its whole subtree; later siblings move up.
        Uploaded files of the subtree are removed once the delete is committed."""
        try:
            workspace, topic = self._lock_topic(user, topic_id)
            # Read under the workspace lock, which uploads also take: no file can be added meanwhile.
            stored_files = self.attachments.storage_keys_in_subtree(topic.id)
            siblings = [t for t in self.topics.list_children(workspace.id, topic.parent_id) if t.id != topic.id]
            deleted_ids = self.topics.subtree_ids(topic.id)
            self.topics.delete(topic)
            moved = _renumber(siblings)
            self.topics.save(*moved)
            self._touch(workspace, utcnow())
            publish(self.session, workspace.id, TOPIC_DELETED, {"ids": [str(i) for i in deleted_ids]}, actor=user.id)
            publish_topics(self.session, workspace.id, moved, user.id)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        if stored_files and self.storage is not None:
            self.storage.delete_quietly(stored_files)

    def copy(self, user: User, workspace_id: uuid.UUID, data: TopicCopy) -> TopicCopyResult:
        """Copies topics (with subtrees and everything attached) into the workspace,
        all or nothing. Copied files are removed again if the copy fails."""
        copier = TopicCopier(self.session, self.storage)
        try:
            self._get_workspace(user, workspace_id, Role.editor)  # the path's workspace first: 404/403 before any 422
            found = self.topics.get_accessible(data.source_topic_ids[0], user.id)
            if found is None:
                raise UnprocessableError.for_field("source_topic_ids.0", SOURCE_NOT_FOUND)
            # Copying out of a workspace needs editor rights there too: otherwise
            # a viewer could duplicate a workspace they may only look at.
            first = require(found, Role.editor, "Topic")
            target = self._lock_workspaces(user, workspace_id, first.workspace_id)

            # Read after locking: the source can no longer change under us.
            source_topics = self.topics.list_for_workspace(first.workspace_id)
            by_id = {topic.id: topic for topic in source_topics}
            for i, topic_id in enumerate(data.source_topic_ids):
                if topic_id not in by_id:
                    raise UnprocessableError.for_field(f"source_topic_ids.{i}", SOURCE_NOT_FOUND)
            if data.parent_id is not None and self.topics.get_in_workspace(data.parent_id, target.id) is None:
                raise UnprocessableError.for_field("parent_id", "Parent topic not found in this workspace")

            roots = top_most(data.source_topic_ids, by_id)
            source = subtrees(roots, source_topics)
            if len(source) > MAX_COPY_TOPICS:
                raise UnprocessableError.for_field(
                    "source_topic_ids", f"Too many topics to copy at once (at most {MAX_COPY_TOPICS}, subtopics included)"
                )

            siblings = self.topics.list_children(target.id, data.parent_id)  # before the copies exist
            offset = (
                (data.position.x - roots[0].position_x, data.position.y - roots[0].position_y)
                if data.position is not None
                else (0.0, 0.0)
            )
            now = utcnow()
            result = copier.copy(
                source,
                roots,
                target_workspace_id=target.id,
                parent_id=data.parent_id,
                offset=offset,
                title_suffix=data.title_suffix,
                now=now,
                user_id=user.id,
            )
            index = len(siblings) if data.index is None else min(data.index, len(siblings))
            siblings[index:index] = result.roots
            self.topics.save(*_renumber(siblings))
            self._touch(target, now)
            # Possibly hundreds of records: others reload the workspace instead.
            publish(self.session, target.id, RESYNC, {}, actor=user.id)
            # Built before the commit, which expires every loaded object.
            response = TopicCopyResult(
                root_topic_ids=[topic.id for topic in result.roots],
                topics=read_topics(self.session, result.topics, user.id),
                relationships=[RelationshipRead.model_validate(r) for r in result.relationships],
                notes=[NoteRead.model_validate(n) for n in result.notes],
                attachments=[AttachmentRead.from_model(a) for a in result.attachments],
                tags_created=[TagRead.model_validate(t) for t in result.tags_created],
                id_map=result.id_map,
                skipped_attachment_ids=result.skipped_attachment_ids,
            )
            self.session.commit()
        except Exception:
            self.session.rollback()
            if self.storage is not None:
                self.storage.delete_quietly(copier.stored_keys)
            raise
        return response

    # --- Field updates -------------------------------------------------------------------------

    def update(self, user: User, topic_id: uuid.UUID, data: TopicUpdate) -> TopicRead:
        """Folding (`is_collapsed`) is the caller's own and needs only viewer
        rights; any other field needs editor rights."""
        sent = data.model_dump(exclude_unset=True)
        collapse = sent.pop("is_collapsed", None)
        topic = self._get_topic(user, topic_id, Role.editor if sent else Role.viewer)
        changes = {field: value for field, value in sent.items() if getattr(topic, field) != value}
        if not changes and collapse is None:
            return self._read(user, topic)
        try:
            if collapse is not None:
                self.topics.set_collapsed(user.id, topic.id, collapse)
            if changes:
                for field, value in changes.items():
                    setattr(topic, field, value)
                now = utcnow()
                if CONTENT_FIELDS & changes.keys():
                    topic.updated_at = now
                    topic.updated_by = user.id
                self.topics.save(topic)
                self._touch(self._get_workspace(user, topic.workspace_id, Role.editor), now)
                publish_topics(self.session, topic.workspace_id, [topic], user.id)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        self.session.refresh(topic)
        return self._read(user, topic)

    # --- Canvas ------------------------------------------------------------------------------------

    def save_positions(self, user: User, workspace_id: uuid.UUID, data: PositionBatch) -> None:
        """Saves many canvas positions atomically. Topic updated_at is untouched;
        the workspace's updated_at changes if any position actually changed."""
        workspace = self._get_workspace(user, workspace_id, Role.editor)
        found = self.topics.get_many_in_workspace([p.topic_id for p in data.positions], workspace.id)
        missing = [
            {"field": f"positions.{index}.topic_id", "message": "Topic not found in this workspace"}
            for index, p in enumerate(data.positions)
            if p.topic_id not in found
        ]
        if missing:
            raise UnprocessableError(errors=missing)
        try:
            changed = []
            for p in data.positions:
                topic = found[p.topic_id]
                if (topic.position_x, topic.position_y) != (p.position_x, p.position_y):
                    topic.position_x, topic.position_y = p.position_x, p.position_y
                    changed.append(topic)
            if changed:
                self.topics.save(*changed)
                self._touch(workspace, utcnow())
                publish_topics(self.session, workspace.id, changed, user.id)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise

    # --- Helpers ----------------------------------------------------------------------------------

    def _read_many(self, user: User, topics: list[Topic]) -> list[TopicRead]:
        return read_topics(self.session, topics, user.id)

    def _read(self, user: User, topic: Topic) -> TopicRead:
        return self._read_many(user, [topic])[0]

    def _get_workspace(self, user: User, workspace_id: uuid.UUID, needed: Role, *, lock: bool = False) -> Workspace:
        return require(self.workspaces.get_accessible(workspace_id, user.id, for_update=lock), needed, "Workspace")

    def _get_topic(self, user: User, topic_id: uuid.UUID, needed: Role) -> Topic:
        return require(self.topics.get_accessible(topic_id, user.id), needed, "Topic")

    def _lock_topic(self, user: User, topic_id: uuid.UUID) -> tuple[Workspace, Topic]:
        """For hierarchy changes (editor rights): locks the topic's workspace, then
        re-reads the topic, which may have been moved or deleted while we waited."""
        workspace_id = self._get_topic(user, topic_id, Role.editor).workspace_id
        workspace = self._get_workspace(user, workspace_id, Role.editor, lock=True)
        topic = self.topics.get_in_workspace(topic_id, workspace.id)
        if topic is None:
            raise NotFoundError("Topic not found")
        return workspace, topic

    def _lock_workspaces(self, user: User, target_id: uuid.UUID, source_id: uuid.UUID) -> Workspace:
        """Locks the target and (if different) the source workspace, in id order so
        that two copies in opposite directions cannot deadlock. Editor rights are
        needed in both. Returns the target."""
        locked: dict[uuid.UUID, Workspace] = {}
        for workspace_id in sorted({target_id, source_id}):
            found = self.workspaces.get_accessible(workspace_id, user.id, for_update=True)
            if found is None and workspace_id != target_id:
                raise UnprocessableError.for_field("source_topic_ids.0", SOURCE_NOT_FOUND)
            locked[workspace_id] = require(found, Role.editor, "Workspace")
        return locked[target_id]

    def _touch(self, workspace: Workspace, now: datetime) -> None:
        workspace.updated_at = now
        self.workspaces.save(workspace)
