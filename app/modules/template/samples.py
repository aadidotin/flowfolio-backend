"""The sample workspace every new account starts with (the "Getting started"
guide), created in the same transaction as the account (so exactly once,
whichever device signs up)."""

import uuid
from datetime import datetime, timedelta

from sqlmodel import Session

from app.modules.template.builder import build_template
from app.modules.template.catalog import CATALOG, GUIDE_TEMPLATE_ID
from app.modules.member.access import Role
from app.modules.member.model import WorkspaceMember
from app.modules.workspace.model import Workspace
from app.modules.workspace.repository import WorkspaceRepository

# (template id, starred). With more than one, the first is the most recently
# updated, so it comes first on the dashboard.
SAMPLE_WORKSPACES = ((GUIDE_TEMPLATE_ID, True),)


def add_sample_workspaces(session: Session, owner_id: uuid.UUID, now: datetime) -> None:
    """Flush only; the caller commits together with the new account."""
    workspaces = WorkspaceRepository(session)
    for i, (template_id, starred) in enumerate(SAMPLE_WORKSPACES):
        template = CATALOG[template_id]
        stamp = now - i * timedelta(seconds=1)
        workspace = workspaces.add(
            Workspace(
                owner_id=owner_id,
                name=template.name,
                description=template.description,
                icon=template.icon,
                color=template.color,
                created_at=stamp,
                updated_at=stamp,
            )
        )
        session.add(
            WorkspaceMember(
                workspace_id=workspace.id, user_id=owner_id, role=Role.owner.value, color=0, is_starred=starred
            )
        )
        session.flush()
        build_template(session, workspace.id, template, stamp, user_id=owner_id)
