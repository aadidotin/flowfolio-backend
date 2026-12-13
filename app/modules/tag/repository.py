import uuid
from collections import defaultdict

from sqlalchemy import and_, delete, func
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.modules.member.model import WorkspaceMember
from app.modules.tag.model import Tag, TopicTag


class TagRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    # --- Tags ------------------------------------------------------------------------------

    def get_accessible(self, tag_id: uuid.UUID, user_id: uuid.UUID) -> tuple[Tag, str] | None:
        """The tag and `user_id`'s role in its workspace (None: not found, or not a member)."""
        statement = (
            select(Tag, WorkspaceMember.role)
            .join(
                WorkspaceMember,
                and_(col(WorkspaceMember.workspace_id) == col(Tag.workspace_id), col(WorkspaceMember.user_id) == user_id),
            )
            .where(Tag.id == tag_id)
        )
        row = self.session.exec(statement).first()
        return (row[0], row[1]) if row else None

    def get_many_in_workspace(self, tag_ids: list[uuid.UUID], workspace_id: uuid.UUID) -> dict[uuid.UUID, Tag]:
        statement = select(Tag).where(col(Tag.id).in_(tag_ids), Tag.workspace_id == workspace_id)
        return {tag.id: tag for tag in self.session.exec(statement).all()}

    def find_by_name(self, workspace_id: uuid.UUID, name: str) -> Tag | None:
        """Case-insensitive match within the workspace."""
        statement = select(Tag).where(Tag.workspace_id == workspace_id, func.lower(Tag.name) == name.lower())
        return self.session.exec(statement).first()

    def list_for_workspace(self, workspace_id: uuid.UUID) -> list[Tag]:
        statement = select(Tag).where(Tag.workspace_id == workspace_id).order_by(func.lower(Tag.name), col(Tag.id))
        return list(self.session.exec(statement).all())

    def list_for_member(self, user_id: uuid.UUID) -> list[Tag]:
        """Every tag in the workspaces `user_id` is a member of and hasn't archived, by name."""
        statement = (
            select(Tag)
            .join(WorkspaceMember, col(WorkspaceMember.workspace_id) == col(Tag.workspace_id))
            .where(col(WorkspaceMember.user_id) == user_id, col(WorkspaceMember.is_archived).is_(False))
            .order_by(func.lower(Tag.name), col(Tag.workspace_id), col(Tag.id))
        )
        return list(self.session.exec(statement).all())

    def count_for_workspace(self, workspace_id: uuid.UUID) -> int:
        return self.session.exec(select(func.count()).select_from(Tag).where(Tag.workspace_id == workspace_id)).one()

    def add_many(self, rows: list[Tag | TopicTag]) -> None:
        """Inserts many rows with one flush (no refresh: callers set every value)."""
        self.session.add_all(rows)
        self.session.flush()

    def add_unless_taken(self, tag: Tag) -> bool:
        """Inserts the tag inside a savepoint. False (and nothing inserted) if a
        concurrent insert took its name first; the rest of the transaction goes on."""
        try:
            with self.session.begin_nested():
                self.session.add(tag)
        except IntegrityError:
            return False
        return True

    def add(self, tag: Tag) -> Tag:
        self.session.add(tag)
        self.session.flush()
        self.session.refresh(tag)
        return tag

    def save(self, tag: Tag) -> None:
        self.session.add(tag)
        self.session.flush()

    def delete(self, tag: Tag) -> None:
        """Deletes the tag; the database removes it from every topic."""
        self.session.delete(tag)
        self.session.flush()

    # --- Topic links --------------------------------------------------------------------------

    def list_for_topic(self, topic_id: uuid.UUID) -> list[Tag]:
        """The topic's tags in the order they were added."""
        statement = (
            select(Tag)
            .join(TopicTag, col(TopicTag.tag_id) == col(Tag.id))
            .where(TopicTag.topic_id == topic_id)
            .order_by(col(TopicTag.position), col(TopicTag.created_at))
        )
        return list(self.session.exec(statement).all())

    def tag_ids_by_topic(self, topic_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[uuid.UUID]]:
        """{topic_id: [tag_id, ...]} in added order, in one query."""
        result: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
        if not topic_ids:
            return result
        statement = (
            select(TopicTag.topic_id, TopicTag.tag_id)
            .where(col(TopicTag.topic_id).in_(topic_ids))
            .order_by(col(TopicTag.topic_id), col(TopicTag.position), col(TopicTag.created_at))
        )
        for topic_id, tag_id in self.session.exec(statement).all():
            result[topic_id].append(tag_id)
        return result

    def get_link(self, topic_id: uuid.UUID, tag_id: uuid.UUID) -> TopicTag | None:
        return self.session.get(TopicTag, (topic_id, tag_id))

    def next_position(self, topic_id: uuid.UUID) -> int:
        current = self.session.exec(
            select(func.max(TopicTag.position)).where(TopicTag.topic_id == topic_id)
        ).one()
        return 0 if current is None else current + 1

    def add_link(self, link: TopicTag) -> None:
        self.session.add(link)
        self.session.flush()

    def delete_link(self, link: TopicTag) -> None:
        self.session.delete(link)
        self.session.flush()

    def delete_links_for_topic(self, topic_id: uuid.UUID) -> None:
        self.session.execute(delete(TopicTag).where(col(TopicTag.topic_id) == topic_id))
        # Keep the identity map consistent with the bulk delete.
        for obj in [o for o in self.session.identity_map.values() if isinstance(o, TopicTag) and o.topic_id == topic_id]:
            self.session.expunge(obj)
        self.session.flush()
