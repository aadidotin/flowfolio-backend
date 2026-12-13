import uuid
from collections.abc import Sequence

from sqlmodel import Session

from app.core.models import utcnow
from app.core.storage import Storage
from app.exceptions import UnprocessableError
from app.middlewares.client_id import current_client_id
from app.modules.attachment.repository import AttachmentRepository
from app.modules.live.events import WORKSPACE_DELETED, WORKSPACE_UPDATED, notify, publish
from app.modules.member.access import Role, check_role, require
from app.modules.member.model import WorkspaceMember
from app.modules.tag.model import Tag
from app.modules.tag.repository import TagRepository
from app.modules.template.builder import build_template
from app.modules.template.catalog import get_template
from app.modules.topic.copier import MAX_COPY_TOPICS, TopicCopier, subtrees
from app.modules.topic.model import Topic
from app.modules.topic.repository import TopicRepository
from app.modules.user.model import User
from app.modules.workspace.model import Workspace
from app.modules.workspace.repository import WorkspaceRepository, WorkspaceScope, WorkspaceSort
from app.modules.workspace.v1.schema import (
    ViewportRead,
    ViewportUpdate,
    WorkspaceCreate,
    WorkspaceCreated,
    WorkspaceDuplicate,
    WorkspaceListItem,
    WorkspacePage,
    WorkspacePreviewTopic,
    WorkspaceRead,
    WorkspaceUpdate,
)

# Shared by every member; changing them counts as editing the workspace (bumps
# updated_at) and needs editor rights. Starring and archiving are personal.
CONTENT_FIELDS = frozenset({"name", "description", "icon", "color"})
PERSONAL_FIELDS = frozenset({"is_starred", "is_archived"})
MAX_NAME_LENGTH = 100
MAX_PREVIEW_TOPICS = 300
WORKSPACE = "Workspace"
SHARED_EVENT_FIELDS = ("name", "description", "icon", "color", "updated_at")


def owner_member(workspace_id: uuid.UUID, user_id: uuid.UUID, *, is_starred: bool = False) -> WorkspaceMember:
    """The member row of a new workspace's creator (colour slot 0)."""
    return WorkspaceMember(workspace_id=workspace_id, user_id=user_id, role=Role.owner.value, color=0, is_starred=is_starred)


def read_workspaces(
    session: Session, user_id: uuid.UUID, workspaces: Sequence[Workspace], *, preview: bool = False
) -> list[WorkspaceListItem]:
    """The DTOs of `workspaces` (all ones `user_id` is a member of), as seen by
    that user, in a constant number of queries."""
    repository = WorkspaceRepository(session)
    ids = [w.id for w in workspaces]
    members = repository.members_of(ids, user_id)
    counts = repository.topic_counts(ids)
    member_counts = repository.member_counts(ids)
    owners = repository.user_names([w.owner_id for w in workspaces])
    last_events = repository.last_event_ids(ids)
    previews = repository.preview_topics(ids, MAX_PREVIEW_TOPICS) if preview else {}
    return [
        WorkspaceListItem.from_model(
            w,
            members[w.id],
            topic_count=counts.get(w.id, 0),
            owner_name=owners.get(w.owner_id, ""),
            member_count=member_counts.get(w.id, 0),
            last_event_id=last_events.get(w.id),
            preview=[
                WorkspacePreviewTopic(id=topic_id, parent_id=parent_id, x=x, y=y)
                for topic_id, parent_id, x, y in previews.get(w.id, [])
            ]
            if preview
            else None,
        )
        for w in workspaces
    ]


class WorkspaceService:
    def __init__(self, session: Session, storage: Storage | None = None) -> None:
        self.storage = storage
        self.session = session
        self.workspaces = WorkspaceRepository(session)
        self.topics = TopicRepository(session)

    def create(self, user: User, data: WorkspaceCreate) -> WorkspaceCreated:
        """Creates the workspace in one transaction with either its root topic (same
        title, icon and color, at the canvas origin) or a template's content."""
        template = None
        if data.template_id is not None:
            template = get_template(data.template_id)
            if template is None:
                raise UnprocessableError.for_field("template_id", "Template not found")
        now = utcnow()  # one instant, so a new workspace has created_at == updated_at
        try:
            workspace = self.workspaces.add(
                Workspace(
                    owner_id=user.id, created_at=now, updated_at=now, **data.model_dump(exclude={"template_id"})
                )
            )
            member = owner_member(workspace.id, user.id)
            self.session.add(member)
            self.session.flush()
            if template is not None:
                root = build_template(self.session, workspace.id, template, now, user_id=user.id)[0]
            else:
                root = self.topics.add(
                    Topic(
                        workspace_id=workspace.id,
                        title=workspace.name,
                        icon=workspace.icon,
                        color=workspace.color,
                        created_at=now,
                        updated_at=now,
                        updated_by=user.id,
                    )
                )
            # Read before the commit expires the objects.
            topic_count = len(template.nodes) if template is not None else 1
            created = WorkspaceCreated.from_model(
                workspace,
                member,
                topic_count=topic_count,
                owner_name=user.full_name,
                member_count=1,
                root_topic_id=root.id,
            )
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return created

    def duplicate(self, user: User, workspace_id: uuid.UUID, data: WorkspaceDuplicate | None) -> WorkspaceRead:
        """Copies the workspace with all its content (tags, topics, links, notes,
        attachments including uploaded files), the user's canvas view and
        folding. The copy belongs to the user (its owner, nobody else a member),
        and is not starred, archived or opened. Editor rights needed. All or nothing."""
        copier = TopicCopier(self.session, self.storage)
        try:
            # Locked like uploads and deletes lock it: its files cannot change meanwhile.
            source = require(
                self.workspaces.get_accessible(workspace_id, user.id, for_update=True), Role.editor, WORKSPACE
            )
            topics = self.topics.list_for_workspace(source.id)
            if len(topics) > MAX_COPY_TOPICS:
                raise UnprocessableError(f"This workspace is too large to duplicate (at most {MAX_COPY_TOPICS} topics)")

            now = utcnow()
            name = data.name if data is not None and data.name is not None else f"{source.name} (copy)"
            copy = self.workspaces.add(
                Workspace(
                    owner_id=user.id,
                    name=name[:MAX_NAME_LENGTH].strip(),
                    description=source.description,
                    icon=source.icon,
                    color=source.color,
                    created_at=now,
                    updated_at=now,
                )
            )
            member = owner_member(copy.id, user.id)
            self.session.add(member)
            self.session.flush()
            # Every tag, used or not.
            tag_repository = TagRepository(self.session)
            source_tags = tag_repository.list_for_workspace(source.id)
            tag_copies = [
                Tag(workspace_id=copy.id, name=tag.name, color=tag.color, created_at=now, updated_at=now)
                for tag in source_tags
            ]
            tag_repository.add_many(tag_copies)

            roots = [topic for topic in topics if topic.parent_id is None]  # listed in sort_order
            if roots:
                copier.copy(
                    subtrees(roots, topics),
                    roots,
                    target_workspace_id=copy.id,
                    parent_id=None,
                    tag_map={tag.id: new.id for tag, new in zip(source_tags, tag_copies, strict=True)},
                    now=now,
                    user_id=user.id,
                )
            viewport = self.workspaces.get_viewport(source.id, user.id)
            if viewport is not None:
                self.workspaces.upsert_viewport(copy.id, user.id, viewport.x, viewport.y, viewport.zoom)
            result = WorkspaceRead.from_model(
                copy, member, topic_count=len(topics), owner_name=user.full_name, member_count=1
            )
            self.session.commit()
        except Exception:
            self.session.rollback()
            if self.storage is not None:
                self.storage.delete_quietly(copier.stored_keys)
            raise
        return result

    def list(
        self,
        user: User,
        *,
        scope: WorkspaceScope = "all",
        archived: bool,
        starred: bool | None,
        opened: bool | None,
        query: str | None,
        sort: WorkspaceSort,
        limit: int,
        offset: int,
        preview: bool = False,
    ) -> WorkspacePage:
        rows, total = self.workspaces.list_for_member(
            user.id,
            scope=scope,
            archived=archived,
            starred=starred,
            opened=opened,
            query=query.strip() if query else None,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        items = read_workspaces(self.session, user.id, [workspace for workspace, _ in rows], preview=preview)
        return WorkspacePage(items=items, total=total, limit=limit, offset=offset)

    def get(self, user: User, workspace_id: uuid.UUID) -> WorkspaceRead:
        return self._read(user, self._get(user, workspace_id, Role.viewer))

    def update(self, user: User, workspace_id: uuid.UUID, data: WorkspaceUpdate) -> WorkspaceRead:
        """Shared fields need editor rights; star and archive are the caller's own."""
        sent = data.model_dump(exclude_unset=True)
        workspace, role = self._get_with_role(user, workspace_id)
        if CONTENT_FIELDS & sent.keys():
            check_role(role, Role.editor)
        member = self.workspaces.get_member(workspace.id, user.id)
        assert member is not None
        shared = {k: v for k, v in sent.items() if k in CONTENT_FIELDS and getattr(workspace, k) != v}
        personal = {k: v for k, v in sent.items() if k in PERSONAL_FIELDS and getattr(member, k) != v}
        if not shared and not personal:
            return self._read(user, workspace)
        try:
            for field, value in shared.items():
                setattr(workspace, field, value)
            if shared:
                workspace.updated_at = utcnow()
                self.workspaces.save(workspace)
            for field, value in personal.items():
                setattr(member, field, value)
            self.session.add(member)
            self.session.flush()
            result = self._read(user, workspace)
            if shared:  # star and archive are personal: nobody else needs to know
                publish(
                    self.session,
                    workspace.id,
                    WORKSPACE_UPDATED,
                    {"id": workspace.id, **{field: getattr(result, field) for field in SHARED_EVENT_FIELDS}},
                    actor=user.id,
                )
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return result

    def mark_opened(self, user: User, workspace_id: uuid.UUID) -> WorkspaceRead:
        workspace = self._get(user, workspace_id, Role.viewer)
        member = self.workspaces.get_member(workspace.id, user.id)
        assert member is not None
        try:
            member.last_opened_at = utcnow()
            self.session.add(member)
            self.session.flush()
            result = self._read(user, workspace)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return result

    def delete(self, user: User, workspace_id: uuid.UUID) -> None:
        """Deletes the workspace and everything in it (owner only); uploaded
        files are removed once the delete is committed."""
        try:
            # Locked like uploads lock it, so no file can be added while we collect them.
            workspace = require(
                self.workspaces.get_accessible(workspace_id, user.id, for_update=True), Role.owner, WORKSPACE
            )
            stored_files = AttachmentRepository(self.session).storage_keys_in_workspace(workspace.id)
            self.workspaces.delete(workspace)
            # Not a live_events row: it would be deleted with the workspace.
            notify(
                self.session,
                {"w": str(workspace.id), "x": WORKSPACE_DELETED, "by": str(user.id), "c": current_client_id.get()},
            )
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        if stored_files and self.storage is not None:
            self.storage.delete_quietly(stored_files)

    def get_viewport(self, user: User, workspace_id: uuid.UUID) -> ViewportRead | None:
        """The user's saved view of the workspace, or None if never saved."""
        self._get(user, workspace_id, Role.viewer)
        viewport = self.workspaces.get_viewport(workspace_id, user.id)
        return ViewportRead.model_validate(viewport) if viewport else None

    def save_viewport(self, user: User, workspace_id: uuid.UUID, data: ViewportUpdate) -> ViewportRead:
        self._get(user, workspace_id, Role.viewer)
        try:
            self.workspaces.upsert_viewport(workspace_id, user.id, data.x, data.y, data.zoom)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        viewport = self.workspaces.get_viewport(workspace_id, user.id)
        assert viewport is not None
        self.session.refresh(viewport)
        return ViewportRead.model_validate(viewport)

    def _read(self, user: User, workspace: Workspace) -> WorkspaceRead:
        return read_workspaces(self.session, user.id, [workspace])[0]

    def _get_with_role(self, user: User, workspace_id: uuid.UUID) -> tuple[Workspace, str]:
        found = self.workspaces.get_accessible(workspace_id, user.id)
        require(found, Role.viewer, WORKSPACE)
        assert found is not None
        return found

    def _get(self, user: User, workspace_id: uuid.UUID, needed: Role) -> Workspace:
        # Not a member: reported as missing, not forbidden, so its existence is not revealed.
        return require(self.workspaces.get_accessible(workspace_id, user.id), needed, WORKSPACE)
