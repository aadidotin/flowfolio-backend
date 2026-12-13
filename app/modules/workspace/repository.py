import uuid
from typing import Literal

from sqlalchemy import and_, func, or_
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import Session, col, select

from app.core.models import utcnow
from app.modules.live.model import LiveEvent
from app.modules.member.model import WorkspaceMember
from app.modules.topic.model import Topic
from app.modules.user.model import User
from app.modules.workspace.model import Workspace, WorkspaceViewport

WorkspaceSort = Literal["updated", "created", "name", "opened"]
WorkspaceScope = Literal["all", "owned", "shared"]


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class WorkspaceRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_accessible(
        self, workspace_id: uuid.UUID, user_id: uuid.UUID, *, for_update: bool = False
    ) -> tuple[Workspace, str] | None:
        """The workspace and `user_id`'s role in it (None: no such workspace, or
        not a member). Reused by other modules to authorise access to anything
        inside a workspace.

        for_update=True locks the workspace row until the transaction ends;
        services use it to serialise changes to a workspace's topic hierarchy
        and its membership."""
        statement = (
            select(Workspace, WorkspaceMember.role)
            .join(
                WorkspaceMember,
                and_(col(WorkspaceMember.workspace_id) == col(Workspace.id), col(WorkspaceMember.user_id) == user_id),
            )
            .where(Workspace.id == workspace_id)
        )
        if for_update:
            statement = statement.with_for_update(of=Workspace).execution_options(populate_existing=True)  # type: ignore[arg-type]
        row = self.session.exec(statement).first()
        return (row[0], row[1]) if row else None

    def get_member(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> WorkspaceMember | None:
        return self.session.get(WorkspaceMember, (workspace_id, user_id))

    def list_for_member(
        self,
        user_id: uuid.UUID,
        *,
        scope: WorkspaceScope,
        archived: bool,
        starred: bool | None,
        opened: bool | None,
        query: str | None,
        sort: WorkspaceSort,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[Workspace, WorkspaceMember]], int]:
        """The user's workspaces with their own member row; star, archive and
        "opened" are the user's own."""
        conditions = [col(WorkspaceMember.user_id) == user_id, col(WorkspaceMember.is_archived) == archived]
        if scope == "owned":
            conditions.append(col(WorkspaceMember.role) == "owner")
        elif scope == "shared":
            conditions.append(col(WorkspaceMember.role) != "owner")
        if starred is not None:
            conditions.append(col(WorkspaceMember.is_starred) == starred)
        if opened is not None:
            opened_col = col(WorkspaceMember.last_opened_at)
            conditions.append(opened_col.is_not(None) if opened else opened_col.is_(None))
        if query:
            pattern = f"%{_escape_like(query)}%"
            conditions.append(
                or_(
                    col(Workspace.name).ilike(pattern, escape="\\"),
                    col(Workspace.description).ilike(pattern, escape="\\"),
                )
            )

        order_by = {
            "updated": [col(Workspace.updated_at).desc()],
            "created": [col(Workspace.created_at).desc()],
            "name": [func.lower(Workspace.name).asc()],
            "opened": [func.coalesce(WorkspaceMember.last_opened_at, Workspace.updated_at).desc()],
        }[sort]

        joined = select(Workspace, WorkspaceMember).join(
            WorkspaceMember, col(WorkspaceMember.workspace_id) == col(Workspace.id)
        )
        total = self.session.exec(
            select(func.count())
            .select_from(Workspace)
            .join(WorkspaceMember, col(WorkspaceMember.workspace_id) == col(Workspace.id))
            .where(*conditions)
        ).one()
        rows = self.session.exec(
            joined.where(*conditions)
            .order_by(*order_by, col(Workspace.id))  # id: stable order for ties
            .limit(limit)
            .offset(offset)
        ).all()
        return [(workspace, member) for workspace, member in rows], total

    def members_of(self, workspace_ids: list[uuid.UUID], user_id: uuid.UUID) -> dict[uuid.UUID, WorkspaceMember]:
        """{workspace_id: user_id's member row}, in one query."""
        if not workspace_ids:
            return {}
        statement = select(WorkspaceMember).where(
            col(WorkspaceMember.workspace_id).in_(workspace_ids), col(WorkspaceMember.user_id) == user_id
        )
        return {member.workspace_id: member for member in self.session.exec(statement).all()}

    def member_counts(self, workspace_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
        if not workspace_ids:
            return {}
        statement = (
            select(WorkspaceMember.workspace_id, func.count())
            .where(col(WorkspaceMember.workspace_id).in_(workspace_ids))
            .group_by(col(WorkspaceMember.workspace_id))
        )
        return {workspace_id: count for workspace_id, count in self.session.exec(statement).all()}

    def last_event_ids(self, workspace_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
        if not workspace_ids:
            return {}
        statement = (
            select(LiveEvent.workspace_id, func.max(LiveEvent.id))
            .where(col(LiveEvent.workspace_id).in_(workspace_ids))
            .group_by(col(LiveEvent.workspace_id))
        )
        return {workspace_id: last for workspace_id, last in self.session.exec(statement).all()}

    def user_names(self, user_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
        if not user_ids:
            return {}
        statement = select(User.id, User.full_name).where(col(User.id).in_(set(user_ids)))
        return {user_id: name for user_id, name in self.session.exec(statement).all()}

    def topic_counts(self, workspace_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
        """{workspace_id: number of topics}, in one query (missing = 0)."""
        if not workspace_ids:
            return {}
        statement = (
            select(Topic.workspace_id, func.count())
            .where(col(Topic.workspace_id).in_(workspace_ids))
            .group_by(col(Topic.workspace_id))
        )
        return {workspace_id: count for workspace_id, count in self.session.exec(statement).all()}

    def preview_topics(
        self, workspace_ids: list[uuid.UUID], per_workspace: int
    ) -> dict[uuid.UUID, list[tuple[uuid.UUID, uuid.UUID | None, float, float]]]:
        """{workspace_id: [(topic_id, parent_id, x, y)]}: at most `per_workspace` each,
        top-level topics first, then left to right (the tidy layout puts deeper
        levels further right), in one query."""
        if not workspace_ids:
            return {}
        rank = (
            func.row_number()
            .over(
                partition_by=col(Topic.workspace_id),
                order_by=(
                    col(Topic.parent_id).is_not(None),
                    col(Topic.position_x),
                    col(Topic.position_y),
                    col(Topic.id),
                ),
            )
            .label("rank")
        )
        ranked = (
            select(Topic.workspace_id, Topic.id, Topic.parent_id, Topic.position_x, Topic.position_y, rank)
            .where(col(Topic.workspace_id).in_(workspace_ids))
            .subquery()
        )
        statement = (
            select(ranked.c.workspace_id, ranked.c.id, ranked.c.parent_id, ranked.c.position_x, ranked.c.position_y)
            .where(ranked.c.rank <= per_workspace)
            .order_by(ranked.c.workspace_id, ranked.c.rank)
        )
        result: dict[uuid.UUID, list[tuple[uuid.UUID, uuid.UUID | None, float, float]]] = {}
        for workspace_id, topic_id, parent_id, x, y in self.session.exec(statement).all():  # type: ignore[call-overload]
            result.setdefault(workspace_id, []).append((topic_id, parent_id, x, y))
        return result

    def add(self, workspace: Workspace) -> Workspace:
        self.session.add(workspace)
        self.session.flush()
        self.session.refresh(workspace)
        return workspace

    def save(self, workspace: Workspace) -> Workspace:
        self.session.add(workspace)
        self.session.flush()
        return workspace

    def delete(self, workspace: Workspace) -> None:
        self.session.delete(workspace)
        self.session.flush()

    # --- Viewports (per user) ---------------------------------------------------------

    def get_viewport(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> WorkspaceViewport | None:
        return self.session.get(WorkspaceViewport, (workspace_id, user_id))

    def upsert_viewport(self, workspace_id: uuid.UUID, user_id: uuid.UUID, x: float, y: float, zoom: float) -> None:
        """Insert or update in one statement, so concurrent saves never collide."""
        now = utcnow()
        statement = insert(WorkspaceViewport).values(
            workspace_id=workspace_id, user_id=user_id, x=x, y=y, zoom=zoom, updated_at=now
        )
        statement = statement.on_conflict_do_update(
            index_elements=["workspace_id", "user_id"],
            set_={"x": x, "y": y, "zoom": zoom, "updated_at": now},
        )
        self.session.execute(statement)
        self.session.flush()
