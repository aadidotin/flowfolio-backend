"""Members and invites (docs/Collaboration_Design.md §5).

A workspace holds at most MAX_MEMBERS people, the owner included. Pending
invites count toward that limit, so an owner can't invite five people and let
the first two win. Joining, inviting and removing all take the workspace row
lock (as topic writes do), so the limit holds under concurrent requests.

An invite is bound to one email address and works through a secret link; only
the SHA-256 of its token is stored. Inviting the same address again (or
resending) replaces the invite: the old link stops working.
"""

import uuid
from datetime import timedelta

from sqlmodel import Session

from app.core.config import settings
from app.core.models import utcnow
from app.core.security import hash_token, new_url_token
from app.exceptions import ConflictError, ForbiddenError, GoneError, NotFoundError, TooManyRequestsError, UnprocessableError
from app.modules.auth.repository import AttemptRepository
from app.modules.email.messages import invite_email
from app.modules.email.outbox import queue_email
from app.modules.live import locks
from app.modules.live.events import MEMBER_ADDED, MEMBER_REMOVED, MEMBER_UPDATED, publish
from app.modules.member.access import Role, check_role, require
from app.modules.member.model import MAX_MEMBERS, WorkspaceInvite, WorkspaceMember
from app.modules.member.repository import MemberRepository
from app.modules.member.v1.schema import (
    InviteCreate,
    InviteCreated,
    InviteInviter,
    InvitePreview,
    InviteRead,
    InviteWorkspace,
    MemberList,
    MemberRead,
    MemberUpdate,
)
from app.modules.user.model import User
from app.modules.workspace.model import Workspace
from app.modules.workspace.repository import WorkspaceRepository
from app.modules.workspace.v1.schema import WorkspaceRead
from app.modules.workspace.v1.service import read_workspaces

WORKSPACE = "Workspace"
INVITE_NOT_FOUND = "Invite not found"
DAY = timedelta(days=1)


def _full(limit: int = MAX_MEMBERS) -> ConflictError:
    return ConflictError(
        f"A workspace can have at most {limit} people, you included", data={"code": "workspace_full", "limit": limit}
    )


def _pending(invite: WorkspaceInvite, now) -> bool:  # type: ignore[no-untyped-def]
    return invite.accepted_at is None and invite.revoked_at is None and invite.expires_at > now


class MemberService:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.members = MemberRepository(session)
        self.workspaces = WorkspaceRepository(session)
        self.attempts = AttemptRepository(session)
        self.queued_emails: list[uuid.UUID] = []  # sent by the router once committed

    # --- Members ------------------------------------------------------------------------------

    def list_members(self, user: User, workspace_id: uuid.UUID) -> MemberList:
        workspace, role = self._get(user, workspace_id, Role.viewer)
        members = [self._member_read(m, u) for m, u in self.members.list_members(workspace.id)]
        invites = self._pending_reads(workspace.id) if role == Role.owner.value else []
        return MemberList(members=members, invites=invites, limit=MAX_MEMBERS)

    def update_role(self, user: User, workspace_id: uuid.UUID, member_id: uuid.UUID, data: MemberUpdate) -> MemberRead:
        try:
            workspace = self._lock(user, workspace_id, Role.owner)
            member = self._get_member(workspace.id, member_id)
            if member.role == Role.owner.value:
                raise ConflictError("The owner's role can't be changed", data={"code": "owner_role_fixed"})
            person = self.members.get_user(member.user_id)
            assert person is not None
            result = self._member_read(member, person)
            if member.role != data.role:
                member.role = data.role
                self.members.save(member)
                if data.role == Role.viewer.value:  # viewers can't type in notes
                    locks.release_for_member(self.session, workspace.id, member.user_id)
                result = self._member_read(member, person)
                publish(self.session, workspace.id, MEMBER_UPDATED, result, actor=user.id)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return result

    def remove(self, user: User, workspace_id: uuid.UUID, member_id: uuid.UUID) -> None:
        """The owner removes someone, or a member leaves (removes themselves)."""
        try:
            workspace = self._lock(user, workspace_id, Role.viewer)
            if member_id != user.id:
                me = self._get_member(workspace.id, user.id)
                check_role(me.role, Role.owner)
            member = self._get_member(workspace.id, member_id)
            if member.role == Role.owner.value:
                raise ConflictError(
                    "The owner can't leave their workspace; delete it instead", data={"code": "owner_cannot_leave"}
                )
            removed = {"user_id": str(member.user_id)}
            locks.release_for_member(self.session, workspace.id, member.user_id)
            self.members.remove_member(member)
            # The hub closes the person's sockets on this workspace (4403) once it hears this.
            publish(self.session, workspace.id, MEMBER_REMOVED, removed, actor=user.id)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise

    # --- Invites (owner) --------------------------------------------------------------------------

    def invite(self, user: User, workspace_id: uuid.UUID, data: InviteCreate) -> InviteCreated:
        try:
            workspace = self._lock(user, workspace_id, Role.owner)
            if data.email == user.email:
                raise UnprocessableError.for_field("email", "You are already in this workspace (you own it)")
            if any(person.email == data.email for _, person in self.members.list_members(workspace.id)):
                raise ConflictError("This person is already a member", data={"code": "already_member"})
            result = self._issue(user, workspace, data.email, data.role)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return result

    def resend(self, user: User, workspace_id: uuid.UUID, invite_id: uuid.UUID) -> InviteCreated:
        """A new link (the old one stops working), a new expiry and a new email."""
        try:
            workspace = self._lock(user, workspace_id, Role.owner)
            invite = self.members.get_invite(workspace.id, invite_id)
            if invite is None or invite.accepted_at is not None or invite.revoked_at is not None:
                raise NotFoundError(INVITE_NOT_FOUND)
            result = self._issue(user, workspace, invite.email, invite.role)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return result

    def cancel(self, user: User, workspace_id: uuid.UUID, invite_id: uuid.UUID) -> None:
        try:
            workspace = self._lock(user, workspace_id, Role.owner)
            invite = self.members.get_invite(workspace.id, invite_id)
            if invite is None or invite.accepted_at is not None or invite.revoked_at is not None:
                raise NotFoundError(INVITE_NOT_FOUND)
            invite.revoked_at = utcnow()
            self.members.save(invite)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise

    # --- Accepting --------------------------------------------------------------------------------

    def preview(self, token: str) -> InvitePreview:
        """What the invite page shows; needs no sign-in."""
        invite = self._find(token)
        workspace = self.session.get(Workspace, invite.workspace_id)
        inviter = self.members.get_user(invite.invited_by)
        assert workspace is not None and inviter is not None  # both cascade-delete the invite
        now = utcnow()
        if invite.accepted_at is not None:
            status = "accepted"
        elif invite.revoked_at is not None:
            status = "revoked"
        elif invite.expires_at <= now:
            status = "expired"
        elif self.members.count_members(workspace.id) >= MAX_MEMBERS:
            status = "full"
        else:
            status = "pending"
        return InvitePreview(
            status=status,  # type: ignore[arg-type]
            email=invite.email,
            role=invite.role,  # type: ignore[arg-type]
            workspace=InviteWorkspace(id=workspace.id, name=workspace.name, icon=workspace.icon, color=workspace.color),
            invited_by=InviteInviter(full_name=inviter.full_name),
        )

    def accept(self, user: User, token: str) -> WorkspaceRead:
        try:
            workspace_id = self._find(token).workspace_id
            workspace = self.members.lock_workspace(workspace_id)
            # Re-read under the lock: it may have been replaced or revoked meanwhile.
            invite = self.members.get_invite_by_token_hash(hash_token(token))
            if workspace is None or invite is None:
                raise NotFoundError(INVITE_NOT_FOUND)
            already = self.members.get_member(workspace.id, user.id)
            if invite.accepted_at is not None:
                if already is None:  # used, and that membership has since ended
                    raise GoneError("This invite has already been used", data={"code": "invite_used"})
                result = self._read_workspace(user, workspace)  # e.g. a double click
                self.session.commit()
                return result
            if invite.revoked_at is not None:
                raise GoneError("This invite was cancelled", data={"code": "invite_revoked"})
            if invite.expires_at <= utcnow():
                raise GoneError("This invite has expired", data={"code": "invite_expired"})
            if invite.email != user.email:
                raise ForbiddenError(
                    f"This invite is for {invite.email}. Sign in with that address to accept it",
                    data={"code": "invite_email_mismatch"},
                )
            invite.accepted_at = utcnow()
            self.members.save(invite)
            if already is None:
                if self.members.count_members(workspace.id) >= MAX_MEMBERS:
                    raise _full()
                free = sorted(set(range(MAX_MEMBERS)) - self.members.used_colors(workspace.id))
                member = WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role=invite.role, color=free[0])
                self.members.add_member(member)
                publish(self.session, workspace.id, MEMBER_ADDED, self._member_read(member, user), actor=user.id)
            # After the event: its last_event_id lets the new member's socket start there.
            result = self._read_workspace(user, workspace)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return result

    # --- Helpers ------------------------------------------------------------------------------------

    def _issue(self, user: User, workspace: Workspace, email: str, role: str) -> InviteCreated:
        """Creates an invite (replacing any open one for the address) and queues its
        email. The caller holds the workspace lock."""
        now = utcnow()
        open_invites = self.members.open_invites(workspace.id)
        replaced = [i for i in open_invites if i.email == email]
        pending_others = [i for i in open_invites if i.email != email and _pending(i, now)]
        if self.members.count_members(workspace.id) + len(pending_others) >= MAX_MEMBERS:
            raise _full()
        self._check_daily_cap(user, now)
        for old in replaced:  # pending or expired: either way, its link stops working
            old.revoked_at = now
        self.members.save(*replaced)

        token = new_url_token()
        invite = WorkspaceInvite(
            workspace_id=workspace.id,
            email=email,
            role=role,
            token_hash=hash_token(token),
            invited_by=user.id,
            created_at=now,
            expires_at=now + timedelta(days=settings.INVITE_EXPIRE_DAYS),
        )
        self.members.add_invite(invite)
        url = f"{settings.FRONTEND_URL.rstrip('/')}/invite/{token}"
        message = invite_email(
            email, inviter=user.full_name, workspace=workspace.name, role=role, url=url, expires_at=invite.expires_at
        )
        self.queued_emails.append(queue_email(self.session, message, invite_id=invite.id))
        return InviteCreated(invite=self._invite_read(invite, "queued"), invite_url=url)

    def _check_daily_cap(self, user: User, now) -> None:  # type: ignore[no-untyped-def]
        # Serialise this user's invites across workspaces (the row lock covers one).
        self.attempts.lock(f"invites:{user.id}")
        recent = self.members.invites_created_since(user.id, now - DAY)
        limit = settings.INVITES_PER_DAY
        if len(recent) >= limit:
            retry_after = recent[len(recent) - limit] + DAY - now
            raise TooManyRequestsError(
                int(retry_after.total_seconds()) + 1, f"You can send at most {limit} invites a day"
            )

    def _pending_reads(self, workspace_id: uuid.UUID) -> list[InviteRead]:
        now = utcnow()
        pending = [i for i in self.members.open_invites(workspace_id) if _pending(i, now)]
        statuses = self.members.email_statuses([i.id for i in pending])
        return [self._invite_read(i, statuses.get(i.id, "queued")) for i in pending]

    @staticmethod
    def _invite_read(invite: WorkspaceInvite, email_status: str) -> InviteRead:
        return InviteRead.model_validate(
            {
                "id": invite.id,
                "email": invite.email,
                "role": invite.role,
                "invited_by": invite.invited_by,
                "created_at": invite.created_at,
                "expires_at": invite.expires_at,
                "email_status": email_status,
            }
        )

    @staticmethod
    def _member_read(member: WorkspaceMember, person: User) -> MemberRead:
        return MemberRead.model_validate(
            {
                "user_id": member.user_id,
                "full_name": person.full_name,
                "email": person.email,
                "role": member.role,
                "color": member.color,
                "joined_at": member.created_at,
            }
        )

    def _read_workspace(self, user: User, workspace: Workspace) -> WorkspaceRead:
        return read_workspaces(self.session, user.id, [workspace])[0]

    def _find(self, token: str) -> WorkspaceInvite:
        invite = self.members.get_invite_by_token_hash(hash_token(token))
        if invite is None:
            raise NotFoundError(INVITE_NOT_FOUND)
        return invite

    def _get(self, user: User, workspace_id: uuid.UUID, needed: Role) -> tuple[Workspace, str]:
        found = self.workspaces.get_accessible(workspace_id, user.id)
        require(found, needed, WORKSPACE)
        assert found is not None
        return found

    def _lock(self, user: User, workspace_id: uuid.UUID, needed: Role) -> Workspace:
        return require(self.workspaces.get_accessible(workspace_id, user.id, for_update=True), needed, WORKSPACE)

    def _get_member(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> WorkspaceMember:
        member = self.members.get_member(workspace_id, user_id)
        if member is None:
            raise NotFoundError("Member not found")
        return member
