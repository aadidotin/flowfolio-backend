"""Data access for workspace members and invites. Flushes only; services commit."""

import uuid
from datetime import datetime

from sqlalchemy import delete, func
from sqlmodel import Session, col, select

from app.modules.email.model import EmailOutbox
from app.modules.member.model import WorkspaceInvite, WorkspaceMember
from app.modules.topic.model import Topic, TopicCollapsed
from app.modules.user.model import User
from app.modules.workspace.model import Workspace, WorkspaceViewport


class MemberRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    # --- Members ------------------------------------------------------------------------------

    def list_members(self, workspace_id: uuid.UUID) -> list[tuple[WorkspaceMember, User]]:
        """Owner first, then by joining order."""
        statement = (
            select(WorkspaceMember, User)
            .join(User, col(User.id) == col(WorkspaceMember.user_id))
            .where(col(WorkspaceMember.workspace_id) == workspace_id)
            .order_by(col(WorkspaceMember.color), col(WorkspaceMember.created_at))
        )
        return list(self.session.exec(statement).all())

    def get_member(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> WorkspaceMember | None:
        return self.session.get(WorkspaceMember, (workspace_id, user_id))

    def count_members(self, workspace_id: uuid.UUID) -> int:
        statement = select(func.count()).where(col(WorkspaceMember.workspace_id) == workspace_id)
        return self.session.exec(statement).one()

    def used_colors(self, workspace_id: uuid.UUID) -> set[int]:
        statement = select(WorkspaceMember.color).where(col(WorkspaceMember.workspace_id) == workspace_id)
        return set(self.session.exec(statement).all())

    def add_member(self, member: WorkspaceMember) -> None:
        self.session.add(member)
        self.session.flush()

    def save(self, *instances: WorkspaceMember | WorkspaceInvite) -> None:
        self.session.add_all(instances)
        self.session.flush()

    def remove_member(self, member: WorkspaceMember) -> None:
        """Deletes the membership and the person's own state in the workspace
        (their folding and canvas view), so rejoining later starts fresh."""
        workspace_id, user_id = member.workspace_id, member.user_id
        topic_ids = select(Topic.id).where(col(Topic.workspace_id) == workspace_id)
        self.session.execute(
            delete(TopicCollapsed).where(
                col(TopicCollapsed.user_id) == user_id, col(TopicCollapsed.topic_id).in_(topic_ids)
            )
        )
        self.session.execute(
            delete(WorkspaceViewport).where(
                col(WorkspaceViewport.workspace_id) == workspace_id, col(WorkspaceViewport.user_id) == user_id
            )
        )
        self.session.delete(member)
        self.session.flush()

    # --- Invites ------------------------------------------------------------------------------

    def open_invites(self, workspace_id: uuid.UUID) -> list[WorkspaceInvite]:
        """Not accepted and not revoked (possibly expired), oldest first."""
        statement = (
            select(WorkspaceInvite)
            .where(
                col(WorkspaceInvite.workspace_id) == workspace_id,
                col(WorkspaceInvite.accepted_at).is_(None),
                col(WorkspaceInvite.revoked_at).is_(None),
            )
            .order_by(col(WorkspaceInvite.created_at))
        )
        return list(self.session.exec(statement).all())

    def get_invite(self, workspace_id: uuid.UUID, invite_id: uuid.UUID) -> WorkspaceInvite | None:
        statement = select(WorkspaceInvite).where(
            col(WorkspaceInvite.id) == invite_id, col(WorkspaceInvite.workspace_id) == workspace_id
        )
        return self.session.exec(statement).first()

    def get_invite_by_token_hash(self, token_hash: str) -> WorkspaceInvite | None:
        statement = select(WorkspaceInvite).where(col(WorkspaceInvite.token_hash) == token_hash)
        return self.session.exec(statement).first()

    def add_invite(self, invite: WorkspaceInvite) -> None:
        self.session.add(invite)
        self.session.flush()

    def invites_created_since(self, user_id: uuid.UUID, since: datetime) -> list[datetime]:
        """created_at of the invites `user_id` created since `since`, oldest first."""
        statement = (
            select(WorkspaceInvite.created_at)
            .where(col(WorkspaceInvite.invited_by) == user_id, col(WorkspaceInvite.created_at) > since)
            .order_by(col(WorkspaceInvite.created_at))
        )
        return list(self.session.exec(statement).all())

    def email_statuses(self, invite_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
        """queued / sent / failed: the state of each invite's newest email."""
        if not invite_ids:
            return {}
        statement = (
            select(EmailOutbox.invite_id, EmailOutbox.sent_at, EmailOutbox.failed_at)
            .where(col(EmailOutbox.invite_id).in_(invite_ids))
            .order_by(col(EmailOutbox.invite_id), col(EmailOutbox.created_at).desc())
            .distinct(col(EmailOutbox.invite_id))
        )
        return {
            invite_id: "sent" if sent_at else "failed" if failed_at else "queued"
            for invite_id, sent_at, failed_at in self.session.exec(statement).all()
            if invite_id is not None
        }

    # --- Lookups --------------------------------------------------------------------------------

    def lock_workspace(self, workspace_id: uuid.UUID) -> Workspace | None:
        """Locks the workspace row: the same lock topic writes take, so joining,
        inviting and removing serialise with each other."""
        statement = select(Workspace).where(col(Workspace.id) == workspace_id).with_for_update()
        return self.session.exec(statement).first()

    def get_user(self, user_id: uuid.UUID) -> User | None:
        return self.session.get(User, user_id)
