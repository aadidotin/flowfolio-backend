"""API v1: aggregates every module's v1 router under the /api/v1 prefix.

The prefix belongs to the version, not to configuration: clients depend on it.
Add each module's router here as its phase lands, e.g.:
    from app.modules.workspace.v1.router import router as workspace_router
    api_router.include_router(template_router, prefix="/templates", tags=["Templates"])
api_router.include_router(workspace_router, prefix="/workspaces", tags=["Workspaces"])
"""

from fastapi import APIRouter

from app.modules.attachment.v1.router import router as attachment_router
from app.modules.attachment.v1.router import topic_attachments_router
from app.modules.auth.v1.router import router as auth_router
from app.modules.live.v1.router import router as live_router
from app.modules.member.v1.router import invite_router
from app.modules.member.v1.router import workspace_router as workspace_members_router
from app.modules.note.v1.router import router as note_router
from app.modules.note.v1.router import topic_notes_router
from app.modules.relationship.v1.router import router as relationship_router
from app.modules.relationship.v1.router import topic_relationships_router, workspace_relationships_router
from app.modules.search.v1.router import router as search_router
from app.modules.tag.v1.router import router as tag_router
from app.modules.tag.v1.router import topic_tags_router, workspace_tags_router
from app.modules.template.v1.router import router as template_router
from app.modules.topic.v1.router import canvas_router as topic_canvas_router
from app.modules.topic.v1.router import router as topic_router
from app.modules.topic.v1.router import workspace_topics_router
from app.modules.user.v1.router import router as user_router
from app.modules.workspace.v1.router import canvas_router as workspace_canvas_router
from app.modules.workspace.v1.router import router as workspace_router
from app.routers import health

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(health.router)
api_router.include_router(auth_router, prefix="/auth", tags=["Auth"])
api_router.include_router(user_router, prefix="/users", tags=["Users"])
api_router.include_router(template_router, prefix="/templates", tags=["Templates"])
api_router.include_router(workspace_router, prefix="/workspaces", tags=["Workspaces"])
api_router.include_router(workspace_members_router, prefix="/workspaces", tags=["Members"])
api_router.include_router(invite_router, prefix="/invites", tags=["Members"])
api_router.include_router(live_router, prefix="/workspaces", tags=["Live"])
api_router.include_router(workspace_topics_router, prefix="/workspaces", tags=["Topics"])
api_router.include_router(topic_router, prefix="/topics", tags=["Topics"])
api_router.include_router(workspace_relationships_router, prefix="/workspaces", tags=["Relationships"])
api_router.include_router(topic_relationships_router, prefix="/topics", tags=["Relationships"])
api_router.include_router(relationship_router, prefix="/relationships", tags=["Relationships"])
api_router.include_router(topic_notes_router, prefix="/topics", tags=["Notes"])
api_router.include_router(note_router, prefix="/notes", tags=["Notes"])
api_router.include_router(workspace_tags_router, prefix="/workspaces", tags=["Tags"])
api_router.include_router(topic_tags_router, prefix="/topics", tags=["Tags"])
api_router.include_router(tag_router, prefix="/tags", tags=["Tags"])
api_router.include_router(topic_attachments_router, prefix="/topics", tags=["Attachments"])
api_router.include_router(attachment_router, prefix="/attachments", tags=["Attachments"])
api_router.include_router(search_router, prefix="/search", tags=["Search"])
api_router.include_router(topic_canvas_router, prefix="/workspaces", tags=["Canvas"])
api_router.include_router(workspace_canvas_router, prefix="/workspaces", tags=["Canvas"])
