import uuid

from sqlalchemy import and_, func
from sqlmodel import Session, col, select

from app.modules.attachment.model import Attachment
from app.modules.member.model import WorkspaceMember
from app.modules.topic.model import Topic


class AttachmentRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_accessible(self, attachment_id: uuid.UUID, user_id: uuid.UUID) -> tuple[Attachment, str] | None:
        """The attachment and `user_id`'s role in its workspace (None: not found, or not a member)."""
        statement = (
            select(Attachment, WorkspaceMember.role)
            .join(Topic, col(Topic.id) == col(Attachment.topic_id))
            .join(
                WorkspaceMember,
                and_(col(WorkspaceMember.workspace_id) == col(Topic.workspace_id), col(WorkspaceMember.user_id) == user_id),
            )
            .where(Attachment.id == attachment_id)
        )
        row = self.session.exec(statement).first()
        return (row[0], row[1]) if row else None

    def list_for_topic(self, topic_id: uuid.UUID) -> list[Attachment]:
        statement = (
            select(Attachment)
            .where(Attachment.topic_id == topic_id)
            .order_by(col(Attachment.created_at), col(Attachment.id))
        )
        return list(self.session.exec(statement).all())

    def storage_keys_in_subtree(self, topic_id: uuid.UUID) -> list[str]:
        """Stored files of the topic and all its descendants."""
        subtree = select(col(Topic.id)).where(Topic.id == topic_id).cte("subtree", recursive=True)
        child = select(col(Topic.id)).join(subtree, col(Topic.parent_id) == subtree.c.id)
        subtree = subtree.union(child)
        statement = select(Attachment.storage_key).where(
            col(Attachment.topic_id).in_(select(subtree.c.id)), col(Attachment.storage_key).is_not(None)
        )
        return [key for key in self.session.exec(statement).all() if key]

    def storage_keys_in_workspace(self, workspace_id: uuid.UUID) -> list[str]:
        statement = (
            select(Attachment.storage_key)
            .join(Topic, col(Topic.id) == col(Attachment.topic_id))
            .where(Topic.workspace_id == workspace_id, col(Attachment.storage_key).is_not(None))
        )
        return [key for key in self.session.exec(statement).all() if key]

    def list_for_topics(self, topic_ids: list[uuid.UUID]) -> list[Attachment]:
        if not topic_ids:
            return []
        statement = (
            select(Attachment)
            .where(col(Attachment.topic_id).in_(topic_ids))
            .order_by(col(Attachment.created_at), col(Attachment.id))
        )
        return list(self.session.exec(statement).all())

    def add_many(self, rows: list[Attachment]) -> None:
        """Inserts many rows with one flush (no refresh: callers set every value)."""
        self.session.add_all(rows)
        self.session.flush()

    def count_by_topic(self, topic_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
        """{topic_id: count} in one query (missing = 0)."""
        if not topic_ids:
            return {}
        statement = (
            select(Attachment.topic_id, func.count())
            .where(col(Attachment.topic_id).in_(topic_ids))
            .group_by(col(Attachment.topic_id))
        )
        return {topic_id: count for topic_id, count in self.session.exec(statement).all()}

    def add(self, attachment: Attachment) -> Attachment:
        self.session.add(attachment)
        self.session.flush()
        self.session.refresh(attachment)
        return attachment

    def save(self, attachment: Attachment) -> None:
        self.session.add(attachment)
        self.session.flush()

    def delete(self, attachment: Attachment) -> None:
        self.session.delete(attachment)
        self.session.flush()


