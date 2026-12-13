"""Relationship business rules.

Checks (on create, and again whenever an endpoint or the type changes):
- both endpoint topics exist in the link's workspace;
- the endpoints differ;
- no other link of the same type joins the same two topics, in either
  direction (409 with the existing link's id).

The database enforces the same rules, so a request that loses a race with a
concurrent change still gets the right error instead of a 500.
"""

import uuid
from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from app.core.models import utcnow
from app.exceptions import ConflictError, UnprocessableError
from app.modules.live.events import RELATIONSHIP_DELETED, RELATIONSHIP_UPSERTED, publish
from app.modules.member.access import Role, require
from app.modules.relationship.model import Relationship
from app.modules.relationship.repository import RelationshipRepository
from app.modules.relationship.v1.schema import (
    RelationshipCreate,
    RelationshipList,
    RelationshipRead,
    RelationshipUpdate,
)
from app.modules.topic.repository import TopicRepository
from app.modules.user.model import User
from app.modules.workspace.model import Workspace
from app.modules.workspace.repository import WorkspaceRepository

DUPLICATE_MESSAGE = "A relationship of this type already joins these two topics"
ENDPOINT_FIELDS = ("source_topic_id", "target_topic_id")


class RelationshipService:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.relationships = RelationshipRepository(session)
        self.topics = TopicRepository(session)
        self.workspaces = WorkspaceRepository(session)

    # --- Queries -------------------------------------------------------------------------

    def list_for_workspace(self, user: User, workspace_id: uuid.UUID) -> RelationshipList:
        self._get_workspace(user, workspace_id, Role.viewer)
        return self._list(self.relationships.list_for_workspace(workspace_id))

    def list_for_topic(self, user: User, topic_id: uuid.UUID) -> RelationshipList:
        require(self.topics.get_accessible(topic_id, user.id), Role.viewer, "Topic")
        return self._list(self.relationships.list_for_topic(topic_id))

    def get(self, user: User, relationship_id: uuid.UUID) -> RelationshipRead:
        return RelationshipRead.model_validate(self._get_relationship(user, relationship_id, Role.viewer))

    # --- Changes ----------------------------------------------------------------------------

    def create(self, user: User, workspace_id: uuid.UUID, data: RelationshipCreate) -> RelationshipRead:
        workspace = self._get_workspace(user, workspace_id, Role.editor)
        self._check_endpoints(workspace.id, data.source_topic_id, data.target_topic_id)
        self._check_not_duplicate(data.source_topic_id, data.target_topic_id, data.relationship_type)
        now = utcnow()
        relationship = Relationship(workspace_id=workspace.id, created_at=now, updated_at=now, **data.model_dump())
        try:
            self.relationships.add(relationship)
            self._touch(workspace, now)
            result = RelationshipRead.model_validate(relationship)
            publish(self.session, workspace.id, RELATIONSHIP_UPSERTED, result, actor=user.id)
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise self._integrity_error(exc, data.source_topic_id, data.target_topic_id, data.relationship_type) from exc
        except Exception:
            self.session.rollback()
            raise
        return result

    def update(self, user: User, relationship_id: uuid.UUID, data: RelationshipUpdate) -> RelationshipRead:
        relationship = self._get_relationship(user, relationship_id, Role.editor)
        changes = {
            field: value
            for field, value in data.model_dump(exclude_unset=True).items()
            if getattr(relationship, field) != value
        }
        if not changes:
            return RelationshipRead.model_validate(relationship)

        source = changes.get("source_topic_id", relationship.source_topic_id)
        target = changes.get("target_topic_id", relationship.target_topic_id)
        relationship_type = changes.get("relationship_type", relationship.relationship_type)
        if changes.keys() & {*ENDPOINT_FIELDS, "relationship_type"}:
            self._check_endpoints(relationship.workspace_id, source, target)
            self._check_not_duplicate(source, target, relationship_type, exclude_id=relationship.id)

        try:
            for field, value in changes.items():
                setattr(relationship, field, value)
            now = utcnow()
            relationship.updated_at = now
            self.relationships.save(relationship)
            self._touch(self._get_workspace(user, relationship.workspace_id, Role.editor), now)
            publish(
                self.session,
                relationship.workspace_id,
                RELATIONSHIP_UPSERTED,
                RelationshipRead.model_validate(relationship),
                actor=user.id,
            )
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise self._integrity_error(exc, source, target, relationship_type, exclude_id=relationship_id) from exc
        except Exception:
            self.session.rollback()
            raise
        self.session.refresh(relationship)
        return RelationshipRead.model_validate(relationship)

    def delete(self, user: User, relationship_id: uuid.UUID) -> None:
        relationship = self._get_relationship(user, relationship_id, Role.editor)
        try:
            workspace = self._get_workspace(user, relationship.workspace_id, Role.editor)
            deleted = {"id": str(relationship.id)}
            self.relationships.delete(relationship)
            self._touch(workspace, utcnow())
            publish(self.session, workspace.id, RELATIONSHIP_DELETED, deleted, actor=user.id)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise

    # --- Checks -------------------------------------------------------------------------------------

    def _check_endpoints(self, workspace_id: uuid.UUID, source: uuid.UUID, target: uuid.UUID) -> None:
        errors = [
            {"field": field, "message": "Topic not found in this workspace"}
            for field, topic_id in zip(ENDPOINT_FIELDS, (source, target), strict=True)
            if self.topics.get_in_workspace(topic_id, workspace_id) is None
        ]
        if errors:
            raise UnprocessableError(errors=errors)
        if source == target:
            raise UnprocessableError.for_field("target_topic_id", "A topic cannot be related to itself")

    def _check_not_duplicate(
        self, source: uuid.UUID, target: uuid.UUID, relationship_type: str, *, exclude_id: uuid.UUID | None = None
    ) -> None:
        existing = self.relationships.find_duplicate(source, target, relationship_type, exclude_id=exclude_id)
        if existing is not None:
            raise ConflictError(DUPLICATE_MESSAGE, data={"existing_relationship_id": str(existing.id)})

    def _integrity_error(
        self,
        exc: IntegrityError,
        source: uuid.UUID,
        target: uuid.UUID,
        relationship_type: str,
        *,
        exclude_id: uuid.UUID | None = None,
    ) -> Exception:
        """Maps a constraint violation from a lost race to the right API error."""
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None) or ""
        if constraint == "uq_relationships_topic_pair_type":
            existing = self.relationships.find_duplicate(source, target, relationship_type, exclude_id=exclude_id)
            data = {"existing_relationship_id": str(existing.id)} if existing else None
            return ConflictError(DUPLICATE_MESSAGE, data=data)
        if constraint.startswith(("fk_relationships_source", "fk_relationships_target")):
            field = "source_topic_id" if "source" in constraint else "target_topic_id"
            return UnprocessableError.for_field(field, "Topic not found in this workspace")
        return exc

    # --- Helpers ------------------------------------------------------------------------------------

    def _list(self, relationships: list[Relationship]) -> RelationshipList:
        return RelationshipList(
            items=[RelationshipRead.model_validate(r) for r in relationships], total=len(relationships)
        )

    def _get_workspace(self, user: User, workspace_id: uuid.UUID, needed: Role) -> Workspace:
        return require(self.workspaces.get_accessible(workspace_id, user.id), needed, "Workspace")

    def _get_relationship(self, user: User, relationship_id: uuid.UUID, needed: Role) -> Relationship:
        return require(self.relationships.get_accessible(relationship_id, user.id), needed, "Relationship")

    def _touch(self, workspace: Workspace, now: datetime) -> None:
        workspace.updated_at = now
        self.workspaces.save(workspace)
