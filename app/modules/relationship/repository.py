import uuid

from sqlalchemy import and_, or_
from sqlmodel import Session, col, select

from app.modules.member.model import WorkspaceMember
from app.modules.relationship.model import Relationship


class RelationshipRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_accessible(self, relationship_id: uuid.UUID, user_id: uuid.UUID) -> tuple[Relationship, str] | None:
        """The relationship and `user_id`'s role in its workspace (None: not found, or not a member)."""
        statement = (
            select(Relationship, WorkspaceMember.role)
            .join(
                WorkspaceMember,
                and_(col(WorkspaceMember.workspace_id) == col(Relationship.workspace_id), col(WorkspaceMember.user_id) == user_id),
            )
            .where(Relationship.id == relationship_id)
        )
        row = self.session.exec(statement).first()
        return (row[0], row[1]) if row else None

    def list_for_workspace(self, workspace_id: uuid.UUID) -> list[Relationship]:
        statement = (
            select(Relationship)
            .where(Relationship.workspace_id == workspace_id)
            .order_by(col(Relationship.created_at), col(Relationship.id))
        )
        return list(self.session.exec(statement).all())

    def list_for_topic(self, topic_id: uuid.UUID) -> list[Relationship]:
        """Links where the topic is the source or the target."""
        statement = (
            select(Relationship)
            .where(or_(Relationship.source_topic_id == topic_id, Relationship.target_topic_id == topic_id))
            .order_by(col(Relationship.created_at), col(Relationship.id))
        )
        return list(self.session.exec(statement).all())

    def find_duplicate(
        self,
        topic_a: uuid.UUID,
        topic_b: uuid.UUID,
        relationship_type: str,
        *,
        exclude_id: uuid.UUID | None = None,
    ) -> Relationship | None:
        """A link of this type between the two topics, in either direction."""
        statement = select(Relationship).where(
            Relationship.relationship_type == relationship_type,
            or_(
                (col(Relationship.source_topic_id) == topic_a) & (col(Relationship.target_topic_id) == topic_b),
                (col(Relationship.source_topic_id) == topic_b) & (col(Relationship.target_topic_id) == topic_a),
            ),
        )
        if exclude_id is not None:
            statement = statement.where(Relationship.id != exclude_id)
        return self.session.exec(statement).first()

    def list_between(self, topic_ids: list[uuid.UUID]) -> list[Relationship]:
        """Links whose source and target are both among `topic_ids`."""
        if not topic_ids:
            return []
        statement = (
            select(Relationship)
            .where(col(Relationship.source_topic_id).in_(topic_ids), col(Relationship.target_topic_id).in_(topic_ids))
            .order_by(col(Relationship.created_at), col(Relationship.id))
        )
        return list(self.session.exec(statement).all())

    def add_many(self, rows: list[Relationship]) -> None:
        """Inserts many rows with one flush (no refresh: callers set every value)."""
        self.session.add_all(rows)
        self.session.flush()

    def add(self, relationship: Relationship) -> Relationship:
        self.session.add(relationship)
        self.session.flush()
        self.session.refresh(relationship)
        return relationship

    def save(self, relationship: Relationship) -> None:
        self.session.add(relationship)
        self.session.flush()

    def delete(self, relationship: Relationship) -> None:
        self.session.delete(relationship)
        self.session.flush()
