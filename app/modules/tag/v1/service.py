"""Tag business rules.

- Creating a tag is find-or-create by name (case-insensitive) within the
  workspace; a new tag without a color gets the next palette color.
- Tag create/rename/recolor/delete do not change any updated_at: tags are the
  workspace's vocabulary. Changing which tags a topic carries counts as
  editing the topic (topic and workspace updated_at move forward).
- Changes to one topic's tags lock that topic row, so concurrent edits of the
  same topic's tags run one after another.
"""

import uuid
from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.models import utcnow
from app.exceptions import ConflictError, NotFoundError, UnprocessableError
from app.modules.live.events import TAG_DELETED, TAG_UPSERTED, publish
from app.modules.member.access import Role, require
from app.modules.tag.model import Tag, TopicTag
from app.modules.tag.repository import TagRepository
from app.modules.tag.v1.schema import TagCreate, TagList, TagRead, TagUpdate, TopicTagsReplace
from app.modules.topic.model import Topic
from app.modules.topic.repository import TopicRepository
from app.modules.user.model import User
from app.modules.workspace.model import Workspace
from app.modules.workspace.repository import WorkspaceRepository

# The web-UI's rotation for new tags (src/domain/content-ops.ts TAG_COLORS).
TAG_COLORS = ("blue", "violet", "emerald", "amber", "rose", "cyan", "slate")
NAME_TAKEN = "A tag with this name already exists in the workspace"


class TagService:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.tags = TagRepository(session)
        self.topics = TopicRepository(session)
        self.workspaces = WorkspaceRepository(session)

    # --- Tags --------------------------------------------------------------------------------

    def create(self, user: User, workspace_id: uuid.UUID, data: TagCreate) -> tuple[TagRead, bool]:
        """Returns (tag, created). An existing tag with the same name (ignoring
        case) is returned unchanged instead of creating a duplicate."""
        workspace = self._get_workspace(user, workspace_id, Role.editor)
        existing = self.tags.find_by_name(workspace.id, data.name)
        if existing is not None:
            return TagRead.model_validate(existing), False
        color = data.color or TAG_COLORS[self.tags.count_for_workspace(workspace.id) % len(TAG_COLORS)]
        now = utcnow()
        tag = Tag(workspace_id=workspace.id, name=data.name, color=color, created_at=now, updated_at=now)
        try:
            self.tags.add(tag)
            publish(self.session, workspace.id, TAG_UPSERTED, TagRead.model_validate(tag), actor=user.id)
            self.session.commit()
        except IntegrityError:
            # Lost a race with a concurrent create of the same name: return theirs.
            self.session.rollback()
            existing = self.tags.find_by_name(workspace.id, data.name)
            if existing is None:
                raise
            return TagRead.model_validate(existing), False
        except Exception:
            self.session.rollback()
            raise
        return TagRead.model_validate(tag), True

    def list_for_workspace(self, user: User, workspace_id: uuid.UUID) -> TagList:
        workspace = self._get_workspace(user, workspace_id, Role.viewer)
        return self._list(self.tags.list_for_workspace(workspace.id))

    def list_all(self, user: User) -> TagList:
        """The tags of every workspace the user is a member of and hasn't archived
        (e.g. for a global tag filter)."""
        return self._list(self.tags.list_for_member(user.id))

    def get(self, user: User, tag_id: uuid.UUID) -> TagRead:
        return TagRead.model_validate(self._get_tag(user, tag_id, Role.viewer))

    def update(self, user: User, tag_id: uuid.UUID, data: TagUpdate) -> TagRead:
        tag = self._get_tag(user, tag_id, Role.editor)
        changes = {
            field: value
            for field, value in data.model_dump(exclude_unset=True).items()
            if getattr(tag, field) != value
        }
        if not changes:
            return TagRead.model_validate(tag)
        if "name" in changes:
            clash = self.tags.find_by_name(tag.workspace_id, changes["name"])
            if clash is not None and clash.id != tag.id:
                raise ConflictError(NAME_TAKEN, data={"existing_tag_id": str(clash.id)})
        try:
            for field, value in changes.items():
                setattr(tag, field, value)
            tag.updated_at = utcnow()
            self.tags.save(tag)
            publish(self.session, tag.workspace_id, TAG_UPSERTED, TagRead.model_validate(tag), actor=user.id)
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise ConflictError(NAME_TAKEN) from exc
        except Exception:
            self.session.rollback()
            raise
        self.session.refresh(tag)
        return TagRead.model_validate(tag)

    def delete(self, user: User, tag_id: uuid.UUID) -> None:
        tag = self._get_tag(user, tag_id, Role.editor)
        try:
            workspace_id, deleted = tag.workspace_id, {"id": str(tag.id)}
            tagged = self.session.exec(select(Topic).join(TopicTag).where(col(TopicTag.tag_id) == tag.id)).all()
            self.tags.delete(tag)
            publish(self.session, workspace_id, TAG_DELETED, deleted, actor=user.id)
            self._publish_topics(user, workspace_id, list(tagged))  # their tag_ids changed
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise

    # --- A topic's tags ------------------------------------------------------------------------------

    def list_for_topic(self, user: User, topic_id: uuid.UUID) -> TagList:
        topic = self._get_topic(user, topic_id, Role.viewer)
        return self._list(self.tags.list_for_topic(topic.id))

    def replace_for_topic(self, user: User, topic_id: uuid.UUID, data: TopicTagsReplace) -> TagList:
        topic = self._lock_topic(user, topic_id)
        try:
            found = self.tags.get_many_in_workspace(data.tag_ids, topic.workspace_id)
            missing = [
                {"field": f"tag_ids.{index}", "message": "Tag not found in this workspace"}
                for index, tag_id in enumerate(data.tag_ids)
                if tag_id not in found
            ]
            if missing:
                raise UnprocessableError(errors=missing)
            current = [t.id for t in self.tags.list_for_topic(topic.id)]
            if current != data.tag_ids:
                now = utcnow()
                self.tags.delete_links_for_topic(topic.id)
                for position, tag_id in enumerate(data.tag_ids):
                    self.tags.add_link(
                        TopicTag(
                            topic_id=topic.id,
                            tag_id=tag_id,
                            workspace_id=topic.workspace_id,
                            position=position,
                            created_at=now,
                        )
                    )
                self._touch(user, topic, now)
                self._publish_topics(user, topic.workspace_id, [topic])
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return self._list(self.tags.list_for_topic(topic.id))

    def add_to_topic(self, user: User, topic_id: uuid.UUID, tag_id: uuid.UUID) -> TagList:
        """Appends the tag to the topic's tags. Already present: no change."""
        topic = self._lock_topic(user, topic_id)
        try:
            tag = self._get_tag(user, tag_id, Role.editor)
            if tag.workspace_id != topic.workspace_id:
                raise UnprocessableError.for_field("tag_id", "Tag not found in this workspace")
            if self.tags.get_link(topic.id, tag.id) is None:
                now = utcnow()
                self.tags.add_link(
                    TopicTag(
                        topic_id=topic.id,
                        tag_id=tag.id,
                        workspace_id=topic.workspace_id,
                        position=self.tags.next_position(topic.id),
                        created_at=now,
                    )
                )
                self._touch(user, topic, now)
                self._publish_topics(user, topic.workspace_id, [topic])
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return self._list(self.tags.list_for_topic(topic.id))

    def remove_from_topic(self, user: User, topic_id: uuid.UUID, tag_id: uuid.UUID) -> None:
        """Removes the tag from the topic. Not on the topic: no change."""
        topic = self._lock_topic(user, topic_id)
        try:
            tag = self._get_tag(user, tag_id, Role.editor)
            link = self.tags.get_link(topic.id, tag.id)
            if link is not None:
                self.tags.delete_link(link)
                self._touch(user, topic, utcnow())
                self._publish_topics(user, topic.workspace_id, [topic])
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise

    # --- Helpers ------------------------------------------------------------------------------------------

    def _list(self, tags: list[Tag]) -> TagList:
        return TagList(items=[TagRead.model_validate(t) for t in tags], total=len(tags))

    def _get_workspace(self, user: User, workspace_id: uuid.UUID, needed: Role) -> Workspace:
        return require(self.workspaces.get_accessible(workspace_id, user.id), needed, "Workspace")

    def _get_tag(self, user: User, tag_id: uuid.UUID, needed: Role) -> Tag:
        return require(self.tags.get_accessible(tag_id, user.id), needed, "Tag")

    def _get_topic(self, user: User, topic_id: uuid.UUID, needed: Role) -> Topic:
        return require(self.topics.get_accessible(topic_id, user.id), needed, "Topic")

    def _lock_topic(self, user: User, topic_id: uuid.UUID) -> Topic:
        """For changing a topic's tags (editor rights)."""
        topic = self._get_topic(user, topic_id, Role.editor)
        locked = self.topics.lock(topic.id)
        if locked is None:  # deleted while we waited for the lock
            raise NotFoundError("Topic not found")
        return locked

    def _publish_topics(self, user: User, workspace_id: uuid.UUID, topics: list[Topic]) -> None:
        from app.modules.topic.v1.service import publish_topics  # the topic service imports tag modules

        publish_topics(self.session, workspace_id, topics, user.id)

    def _touch(self, user: User, topic: Topic, now: datetime) -> None:
        """Changing a topic's tags edits the topic, and so its workspace."""
        topic.updated_at = now
        topic.updated_by = user.id
        self.topics.save(topic)
        workspace = self.session.get(Workspace, topic.workspace_id)
        if workspace is not None:
            workspace.updated_at = now
            self.workspaces.save(workspace)
