import uuid

from sqlalchemy import and_, delete, exists
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import Session, col, select

from app.modules.member.model import WorkspaceMember
from app.modules.tag.model import TopicTag
from app.modules.topic.model import Topic, TopicCollapsed


class TopicRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_accessible(self, topic_id: uuid.UUID, user_id: uuid.UUID) -> tuple[Topic, str] | None:
        """The topic and `user_id`'s role in its workspace (None: no such topic, or not a member)."""
        statement = (
            select(Topic, WorkspaceMember.role)
            .join(
                WorkspaceMember,
                and_(col(WorkspaceMember.workspace_id) == col(Topic.workspace_id), col(WorkspaceMember.user_id) == user_id),
            )
            .where(Topic.id == topic_id)
        )
        row = self.session.exec(statement).first()
        return (row[0], row[1]) if row else None

    def get_in_workspace(self, topic_id: uuid.UUID, workspace_id: uuid.UUID) -> Topic | None:
        """Fresh read (bypasses the session cache), for use after locking the workspace."""
        statement = (
            select(Topic)
            .where(Topic.id == topic_id, Topic.workspace_id == workspace_id)
            .execution_options(populate_existing=True)
        )
        return self.session.exec(statement).first()

    def list_for_workspace(self, workspace_id: uuid.UUID, *, tag_ids: list[uuid.UUID] | None = None) -> list[Topic]:
        """All topics of the workspace; with `tag_ids`, only topics carrying any of them."""
        statement = select(Topic).where(Topic.workspace_id == workspace_id)
        if tag_ids:
            statement = statement.where(
                exists().where(col(TopicTag.topic_id) == col(Topic.id), col(TopicTag.tag_id).in_(tag_ids))
            )
        statement = statement.order_by(col(Topic.parent_id).asc().nulls_first(), col(Topic.sort_order), col(Topic.id))
        return list(self.session.exec(statement).all())

    def lock(self, topic_id: uuid.UUID) -> Topic | None:
        """Locks the topic row until the transaction ends (fresh read)."""
        statement = (
            select(Topic).where(Topic.id == topic_id).with_for_update().execution_options(populate_existing=True)
        )
        return self.session.exec(statement).first()

    def list_children(self, workspace_id: uuid.UUID, parent_id: uuid.UUID | None) -> list[Topic]:
        """Direct children of `parent_id` (top-level topics when None), in order."""
        parent_condition = col(Topic.parent_id).is_(None) if parent_id is None else Topic.parent_id == parent_id
        statement = (
            select(Topic)
            .where(Topic.workspace_id == workspace_id, parent_condition)
            .order_by(col(Topic.sort_order), col(Topic.id))
            .execution_options(populate_existing=True)
        )
        return list(self.session.exec(statement).all())

    def get_many_in_workspace(self, topic_ids: list[uuid.UUID], workspace_id: uuid.UUID) -> dict[uuid.UUID, Topic]:
        statement = select(Topic).where(col(Topic.id).in_(topic_ids), Topic.workspace_id == workspace_id)
        return {topic.id: topic for topic in self.session.exec(statement).all()}

    def get_ancestor_ids(self, topic_id: uuid.UUID) -> set[uuid.UUID]:
        """`topic_id` and all of its ancestors (recursive CTE)."""
        lineage = select(col(Topic.id), col(Topic.parent_id)).where(Topic.id == topic_id).cte(
            "lineage", recursive=True
        )
        lineage = lineage.union(  # UNION (not ALL): terminates even on bad data
            select(col(Topic.id), col(Topic.parent_id)).join(lineage, col(Topic.id) == lineage.c.parent_id)
        )
        return set(self.session.exec(select(lineage.c.id)).all())

    def subtree_ids(self, topic_id: uuid.UUID) -> list[uuid.UUID]:
        """`topic_id` and all of its descendants (recursive CTE)."""
        subtree = select(col(Topic.id)).where(Topic.id == topic_id).cte("subtree", recursive=True)
        subtree = subtree.union(select(col(Topic.id)).join(subtree, col(Topic.parent_id) == subtree.c.id))
        return list(self.session.exec(select(subtree.c.id)).all())

    def add_many(self, rows: list[Topic]) -> None:
        """Inserts many rows with one flush (no refresh: callers set every value)."""
        self.session.add_all(rows)
        self.session.flush()

    def add(self, topic: Topic) -> Topic:
        self.session.add(topic)
        self.session.flush()
        self.session.refresh(topic)
        return topic

    def save(self, *topics: Topic) -> None:
        for topic in topics:
            self.session.add(topic)
        self.session.flush()

    def delete(self, topic: Topic) -> None:
        """Deletes the topic; the database cascades to its whole subtree."""
        self.session.delete(topic)
        self.session.flush()

    # --- Folding (per person) ------------------------------------------------------------------

    def collapsed_ids(self, user_id: uuid.UUID, topic_ids: list[uuid.UUID]) -> set[uuid.UUID]:
        """Which of `topic_ids` the user has folded."""
        if not topic_ids:
            return set()
        statement = select(TopicCollapsed.topic_id).where(
            TopicCollapsed.user_id == user_id, col(TopicCollapsed.topic_id).in_(topic_ids)
        )
        return set(self.session.exec(statement).all())

    def add_collapsed(self, user_id: uuid.UUID, topic_ids: list[uuid.UUID]) -> None:
        if topic_ids:
            self.session.add_all([TopicCollapsed(user_id=user_id, topic_id=topic_id) for topic_id in topic_ids])
            self.session.flush()

    def set_collapsed(self, user_id: uuid.UUID, topic_id: uuid.UUID, collapsed: bool) -> None:
        """Idempotent in both directions (safe under concurrent requests)."""
        if collapsed:
            statement = (
                insert(TopicCollapsed).values(user_id=user_id, topic_id=topic_id).on_conflict_do_nothing()
            )
            self.session.execute(statement)
        else:
            self.session.execute(
                delete(TopicCollapsed).where(
                    col(TopicCollapsed.user_id) == user_id, col(TopicCollapsed.topic_id) == topic_id
                )
            )
        self.session.flush()

