"""Recording changes for live delivery (docs/Collaboration_Design.md §6.4-6.5).

`publish` writes a `live_events` row in the caller's transaction and NOTIFYs
the workers, which PostgreSQL delivers only if that transaction commits: a
change that is rolled back is never announced.

Call it **last** in a service method, right before the commit. It takes a
per-workspace advisory lock held until the commit, so the event ids of one
workspace are handed out in commit order; a worker that has sent event N can
then safely ask for "everything after N".

The actor is passed in explicitly. (A ContextVar set in the auth dependency
would not reach the service: sync dependencies run in a worker thread on a
copy of the context.) The browser tab comes from the X-Client-Id ContextVar,
which middleware sets before the endpoint runs.
"""

import json
import uuid
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel
from sqlalchemy import text
from sqlmodel import Session

from app.middlewares.client_id import current_client_id
from app.modules.live.model import LiveEvent

CHANNEL = "live"

WORKSPACE_UPDATED = "workspace.updated"
WORKSPACE_DELETED = "workspace.deleted"
TOPIC_UPSERTED = "topic.upserted"
TOPIC_DELETED = "topic.deleted"
NOTE_UPSERTED = "note.upserted"
NOTE_DELETED = "note.deleted"
ATTACHMENT_UPSERTED = "attachment.upserted"
ATTACHMENT_DELETED = "attachment.deleted"
RELATIONSHIP_UPSERTED = "relationship.upserted"
RELATIONSHIP_DELETED = "relationship.deleted"
TAG_UPSERTED = "tag.upserted"
TAG_DELETED = "tag.deleted"
MEMBER_ADDED = "member.added"
MEMBER_UPDATED = "member.updated"
MEMBER_REMOVED = "member.removed"
RESYNC = "resync"


def to_json(data: BaseModel | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(data, BaseModel):
        return data.model_dump(mode="json")
    return json.loads(json.dumps(data, default=str))


def publish(
    session: Session,
    workspace_id: uuid.UUID,
    kind: str,
    data: BaseModel | Mapping[str, Any],
    *,
    actor: uuid.UUID | None,
) -> int:
    """Records a change of `workspace_id` made by `actor`; returns the event id."""
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"live:{workspace_id}"}
    )
    row = LiveEvent(
        workspace_id=workspace_id,
        kind=kind,
        data=to_json(data),
        actor_user_id=actor,
        client_id=current_client_id.get(),
    )
    session.add(row)
    session.flush()
    assert row.id is not None
    notify(session, {"w": str(workspace_id), "e": row.id})
    return row.id


def notify(session: Session, payload: Mapping[str, Any]) -> None:
    """A NOTIFY to every worker (delivered when the transaction commits). For
    short-lived messages (presence, locks, a deleted workspace); at most 8000 bytes."""
    session.execute(text("SELECT pg_notify(:channel, :payload)"), {"channel": CHANNEL, "payload": json.dumps(payload, default=str)})
