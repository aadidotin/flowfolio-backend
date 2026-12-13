"""The live hub: one per worker process (docs/Collaboration_Design.md §6.6).

It holds this worker's sockets, keeps one LISTEN connection to PostgreSQL and
forwards what it hears to the sockets of the workspace concerned:

- `{"w", "e"}`: a change was committed (a `live_events` row). The hub reads
  every event of `w` after the last one each socket has seen, in id order, so
  coalesced or out-of-order notifications don't matter.
- `{"w", "x", ...}`: short-lived messages (presence, locks, a deleted
  workspace, "close this socket"), forwarded as they are.

Everything runs on the event loop; database work goes to a worker thread
(`anyio.to_thread`) with the app's ordinary sync sessions. Each socket has a
bounded outgoing queue drained by its own task, so a slow client never holds
up the others (overflow closes it with 1013; it reconnects and catches up).
"""

import asyncio
import json
import logging
import time
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import anyio
import psycopg
from sqlalchemy import delete, func, true, update
from sqlmodel import Session, col, select
from starlette.websockets import WebSocket, WebSocketState

from app.core.config import settings
from app.core.models import utcnow
from app.core.security import InvalidTokenError, decode_token
from app.modules.auth.repository import AuthRepository
from app.modules.live import locks
from app.modules.live.events import MEMBER_REMOVED, MEMBER_UPDATED, WORKSPACE_DELETED, notify
from app.modules.live.model import LiveConnection, LiveEvent
from app.modules.member.access import Role, has_role
from app.modules.member.model import WorkspaceMember
from app.modules.user.model import User

logger = logging.getLogger("app.live")

# Close codes (the web app reacts to these).
NORMAL = 1000
RESTARTING = 1012
OVERLOADED = 1013
AUTH_FAILED = 4401
REMOVED = 4403
NO_ACCESS = 4404
TOO_MANY_TABS = 4409

QUEUE_SIZE = 1000
MAX_SOCKETS_PER_USER = 5  # per workspace
CATCH_UP_LIMIT = 500
FETCH_BATCH = 1000
ALIVE = timedelta(seconds=90)  # a connection row older than this is a crashed worker's
RECONNECT_DELAYS = (1, 2, 5, 10, 30)

SessionFactory = Callable[[], Session]


class AuthFailure(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class Identity:
    """Who a socket belongs to, from its access token."""

    user_id: uuid.UUID
    session_id: uuid.UUID
    full_name: str
    role: str
    color: int
    token_expires_at: datetime


@dataclass(eq=False)
class Connection:
    websocket: WebSocket
    workspace_id: uuid.UUID
    identity: Identity
    client_id: str | None
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    cursor: int = 0  # the last event id this socket was sent
    queue: asyncio.Queue[dict[str, Any] | int] = field(default_factory=lambda: asyncio.Queue(QUEUE_SIZE))
    closing: bool = False

    @property
    def user_id(self) -> uuid.UUID:
        return self.identity.user_id

    def send(self, message: dict[str, Any]) -> None:
        """Queues a message; never blocks."""
        if self.closing:
            return
        try:
            self.queue.put_nowait(message)
        except asyncio.QueueFull:
            logger.warning("Live socket %s can't keep up; closing it", self.id)
            self.close(OVERLOADED)

    def close(self, code: int) -> None:
        """Closes the socket once the messages already queued are sent (all of
        them are dropped if the queue is full)."""
        if self.closing:
            return
        self.closing = True
        if self.queue.full():
            while not self.queue.empty():
                self.queue.get_nowait()
        self.queue.put_nowait(code)


class Hub:
    def __init__(
        self,
        session_factory: SessionFactory,
        dsn: str,
        *,
        heartbeat_seconds: float = 30,
        recheck_seconds: float = 60,
    ) -> None:
        self.session_factory = session_factory
        self.dsn = dsn
        self.heartbeat_seconds = heartbeat_seconds
        self.recheck_seconds = recheck_seconds
        self.workspaces: dict[uuid.UUID, set[Connection]] = defaultdict(set)
        self.connections: dict[uuid.UUID, Connection] = {}
        self.listening = asyncio.Event()
        self._fetching: dict[uuid.UUID, asyncio.Task[None]] = {}
        self._dirty: set[uuid.UUID] = set()
        self._tasks: list[asyncio.Task[None]] = []

    # --- Lifecycle ---------------------------------------------------------------------------

    async def start(self, *, wait: float = 10) -> None:
        self._tasks = [asyncio.create_task(self._listen()), asyncio.create_task(self._housekeeping())]
        try:
            await asyncio.wait_for(self.listening.wait(), wait)
        except asyncio.TimeoutError:
            logger.error("Live hub: no LISTEN connection yet; retrying in the background")

    async def stop(self) -> None:
        """Closes every socket with 1012 (clients reconnect) and removes this
        worker's connection rows."""
        connections = list(self.connections.values())
        for conn in connections:
            conn.close(RESTARTING)
        await asyncio.sleep(0.1)  # let the writers send their close frames
        for task in [*self._tasks, *self._fetching.values()]:
            task.cancel()
        for task in [*self._tasks, *self._fetching.values()]:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if connections:
            await anyio.to_thread.run_sync(self._forget_all, [c.id for c in connections])

    # --- Sockets ------------------------------------------------------------------------------

    def authenticate(self, token: str, workspace_id: uuid.UUID) -> Identity:
        """(Thread.) The token's user, if the session is live and the user a
        member of the workspace."""
        try:
            claims = decode_token(token, "access")
        except InvalidTokenError:
            raise AuthFailure(AUTH_FAILED) from None
        with self.session_factory() as session:
            user = AuthRepository(session).get_active_session_user(claims.session_id, claims.user_id)
            if user is None:
                raise AuthFailure(AUTH_FAILED)
            member = session.get(WorkspaceMember, (workspace_id, user.id))
            if member is None:
                raise AuthFailure(NO_ACCESS)
            return Identity(user.id, claims.session_id, user.full_name, member.role, member.color, claims.expires_at)

    async def register(self, conn: Connection, since: int | None) -> None:
        """Records the connection, sends `ready` (and the missed events), then
        starts delivering live events to it."""
        ready, events, evicted = await anyio.to_thread.run_sync(self._open, conn, since)
        conn.cursor = ready["last_event_id"] or 0
        conn.send(ready)
        for event in events:
            conn.send(self._event_message(conn, event))
        self.workspaces[conn.workspace_id].add(conn)
        self.connections[conn.id] = conn
        for connection_id in evicted:
            self._close_local(connection_id, TOO_MANY_TABS)
        # Anything committed between reading last_event_id and registering.
        self._schedule_fetch(conn.workspace_id)

    async def unregister(self, conn: Connection) -> None:
        conn.closing = True
        self.workspaces[conn.workspace_id].discard(conn)
        if not self.workspaces[conn.workspace_id]:
            del self.workspaces[conn.workspace_id]
        self.connections.pop(conn.id, None)
        try:
            await anyio.to_thread.run_sync(self._close, conn)
        except Exception:
            logger.exception("Could not clean up live connection %s", conn.id)

    async def writer(self, conn: Connection) -> None:
        """Sends the connection's queued messages, in order, until it closes."""
        while True:
            item = await conn.queue.get()
            if isinstance(item, int):
                if conn.websocket.application_state != WebSocketState.DISCONNECTED:
                    await conn.websocket.close(code=item)
                return
            await conn.websocket.send_json(item)

    # --- Client messages (thread) ----------------------------------------------------------

    def refresh_identity(self, conn: Connection, token: str) -> None:
        """A fresh access token for an open socket (same user)."""
        identity = self.authenticate(token, conn.workspace_id)
        if identity.user_id != conn.user_id:
            raise AuthFailure(AUTH_FAILED)
        conn.identity = identity

    def select(self, conn: Connection, topic_id: uuid.UUID | None) -> None:
        with self.session_factory() as session:
            session.execute(
                update(LiveConnection).where(col(LiveConnection.id) == conn.id).values(selected_topic_id=topic_id)
            )
            notify(session, self._presence(conn, "select", topic_id))
            session.commit()

    def lock(self, conn: Connection, note_id: uuid.UUID, action: str) -> dict[str, Any] | None:
        """lock / renew / unlock a note; returns the `lock.result` for the sender
        (None for unlock) and tells everyone about the change."""
        with self.session_factory() as session:
            topic_id = locks.note_in_workspace(session, note_id, conn.workspace_id)
            if topic_id is None:
                return {"type": "lock.result", "note_id": str(note_id), "ok": False, "holder": None}
            if action == "unlock":
                if locks.release(session, note_id, conn.id):
                    notify(session, locks.lock_message(conn.workspace_id, note_id, topic_id, None))
                session.commit()
                return None
            if not has_role(conn.identity.role, Role.editor):
                return {"type": "lock.result", "note_id": str(note_id), "ok": False, "holder": None}
            if action == "lock":
                expires = locks.take(session, note_id, conn.workspace_id, conn.user_id, conn.id)
            else:
                expires = locks.renew(session, note_id, conn.id)
            if expires is None:
                found = locks.active_holder(session, note_id)
                holder = _holder(found[0].user_id, found[0].connection_id, found[0].expires_at) if found else None
                session.commit()
                return {"type": "lock.result", "note_id": str(note_id), "ok": False, "holder": holder}
            holder = _holder(conn.user_id, conn.id, expires)
            notify(session, locks.lock_message(conn.workspace_id, note_id, topic_id, holder))
            session.commit()
            return {"type": "lock.result", "note_id": str(note_id), "ok": True, "holder": holder}

    # --- Database work (thread) ------------------------------------------------------------

    def _open(self, conn: Connection, since: int | None) -> tuple[dict[str, Any], list[LiveEvent], list[uuid.UUID]]:
        workspace_id = conn.workspace_id
        with self.session_factory() as session:
            session.add(
                LiveConnection(
                    id=conn.id, workspace_id=workspace_id, user_id=conn.user_id, client_id=conn.client_id
                )
            )
            session.flush()
            alive_since = utcnow() - ALIVE
            mine = session.exec(
                select(LiveConnection.id)
                .where(
                    col(LiveConnection.workspace_id) == workspace_id,
                    col(LiveConnection.user_id) == conn.user_id,
                    col(LiveConnection.last_seen_at) > alive_since,
                )
                .order_by(col(LiveConnection.connected_at), col(LiveConnection.id))
            ).all()
            evicted = [c for c in mine if c != conn.id][: max(0, len(mine) - MAX_SOCKETS_PER_USER)]
            for connection_id in evicted:  # the socket may be on another worker
                notify(session, {"w": str(workspace_id), "x": "close", "conn": str(connection_id), "code": TOO_MANY_TABS})

            presence = session.exec(
                select(LiveConnection, User.full_name, WorkspaceMember.color)
                .join(User, col(User.id) == col(LiveConnection.user_id))
                .join(
                    WorkspaceMember,
                    (col(WorkspaceMember.workspace_id) == col(LiveConnection.workspace_id))
                    & (col(WorkspaceMember.user_id) == col(LiveConnection.user_id)),
                )
                .where(
                    col(LiveConnection.workspace_id) == workspace_id,
                    col(LiveConnection.last_seen_at) > alive_since,
                    col(LiveConnection.id).not_in(evicted) if evicted else true(),
                )
                .order_by(col(LiveConnection.connected_at))
            ).all()
            active_locks = locks.active_in_workspace(session, workspace_id)
            last_event_id = session.exec(
                select(func.max(LiveEvent.id)).where(col(LiveEvent.workspace_id) == workspace_id)
            ).one()
            events, resync = self._catch_up(session, workspace_id, since, last_event_id)
            ready = {
                "type": "ready",
                "connection_id": str(conn.id),
                "role": conn.identity.role,
                "color": conn.identity.color,
                "last_event_id": last_event_id,
                "resync": resync,
                "presence": [
                    {
                        "connection_id": str(row.id),
                        "user_id": str(row.user_id),
                        "full_name": name,
                        "color": color,
                        "selected_topic_id": str(row.selected_topic_id) if row.selected_topic_id else None,
                    }
                    for row, name, color in presence
                ],
                "locks": [
                    {"note_id": str(lock.note_id), "topic_id": str(topic_id), **_holder(lock.user_id, lock.connection_id, lock.expires_at)}
                    for lock, topic_id in active_locks
                ],
            }
            notify(session, self._presence(conn, "join", None))
            session.commit()
        return ready, events, evicted

    @staticmethod
    def _catch_up(
        session: Session, workspace_id: uuid.UUID, since: int | None, last_event_id: int | None
    ) -> tuple[list[LiveEvent], bool]:
        """The events after `since`, or resync=True if they can't all be sent:
        too many, or some may already have been purged."""
        if since is None or last_event_id is None or since >= last_event_id:
            return [], False
        count = session.exec(
            select(func.count()).where(col(LiveEvent.workspace_id) == workspace_id, col(LiveEvent.id) > since)
        ).one()
        if count > CATCH_UP_LIMIT:
            return [], True
        events = list(
            session.exec(
                select(LiveEvent)
                .where(col(LiveEvent.workspace_id) == workspace_id, col(LiveEvent.id) > since, col(LiveEvent.id) <= last_event_id)
                .order_by(col(LiveEvent.id))
            ).all()
        )
        retention = utcnow() - timedelta(hours=settings.LIVE_EVENT_RETENTION_HOURS)
        # Ids grow with time within a workspace. If the event `since` names is
        # gone, older ones after it may have been purged too: can't prove nothing is missing.
        since_present = since == 0 or session.exec(
            select(LiveEvent.id).where(col(LiveEvent.workspace_id) == workspace_id, col(LiveEvent.id) == since)
        ).first() is not None
        if events and (events[0].created_at < retention or not since_present):
            return [], True
        for event in events:
            session.expunge(event)
        return events, False

    def _events_after(self, workspace_id: uuid.UUID, after: int) -> list[LiveEvent]:
        with self.session_factory() as session:
            rows = list(
                session.exec(
                    select(LiveEvent)
                    .where(col(LiveEvent.workspace_id) == workspace_id, col(LiveEvent.id) > after)
                    .order_by(col(LiveEvent.id))
                    .limit(FETCH_BATCH)
                ).all()
            )
            for row in rows:
                session.expunge(row)
            return rows

    def _close(self, conn: Connection) -> None:
        with self.session_factory() as session:
            session.execute(delete(LiveConnection).where(col(LiveConnection.id) == conn.id))
            for lock in locks.shorten_for_connection(session, conn.id):
                topic_id = locks.note_in_workspace(session, lock.note_id, conn.workspace_id)
                if topic_id is not None:
                    holder = _holder(lock.user_id, lock.connection_id, lock.expires_at)
                    notify(session, locks.lock_message(conn.workspace_id, lock.note_id, topic_id, holder))
            notify(session, self._presence(conn, "leave", None))
            session.commit()

    def _forget_all(self, connection_ids: list[uuid.UUID]) -> None:
        with self.session_factory() as session:
            session.execute(delete(LiveConnection).where(col(LiveConnection.id).in_(connection_ids)))
            for connection_id in connection_ids:
                locks.shorten_for_connection(session, connection_id)
            session.commit()

    def _touch_connections(self, connection_ids: list[uuid.UUID]) -> None:
        with self.session_factory() as session:
            session.execute(
                update(LiveConnection).where(col(LiveConnection.id).in_(connection_ids)).values(last_seen_at=func.now())
            )
            session.commit()

    def _still_allowed(self, conns: list[Connection]) -> dict[uuid.UUID, int]:
        """Close codes for sockets whose session ended or membership is gone."""
        refused = {}
        with self.session_factory() as session:
            auth = AuthRepository(session)
            for conn in conns:
                if auth.get_active_session_user(conn.identity.session_id, conn.user_id) is None:
                    refused[conn.id] = AUTH_FAILED
                elif session.get(WorkspaceMember, (conn.workspace_id, conn.user_id)) is None:
                    refused[conn.id] = REMOVED
        return refused

    # --- The LISTEN connection -----------------------------------------------------------

    async def _listen(self) -> None:
        attempt = 0
        while True:
            try:
                async with await psycopg.AsyncConnection.connect(self.dsn, autocommit=True) as db:
                    await db.execute("LISTEN live")
                    if attempt:
                        logger.info("Live hub: LISTEN connection restored")
                        for workspace_id in list(self.workspaces):  # whatever came meanwhile
                            self._schedule_fetch(workspace_id)
                    attempt = 0
                    self.listening.set()
                    async for message in db.notifies():
                        self._on_notify(message.payload)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.listening.clear()
                delay = RECONNECT_DELAYS[min(attempt, len(RECONNECT_DELAYS) - 1)]
                attempt += 1
                logger.exception("Live hub: LISTEN connection lost; reconnecting in %s s", delay)
                await asyncio.sleep(delay)

    def _on_notify(self, payload: str) -> None:
        try:
            message = json.loads(payload)
            workspace_id = uuid.UUID(message["w"])
        except (ValueError, KeyError, TypeError):
            logger.warning("Live hub: ignoring a malformed notification")
            return
        if workspace_id not in self.workspaces:
            return
        if "e" in message:
            self._schedule_fetch(workspace_id)
            return
        kind = message.get("x")
        if kind == "presence" or kind == "lock":
            out = {k: v for k, v in message.items() if k not in ("w", "x")}
            for conn in list(self.workspaces.get(workspace_id, ())):
                conn.send({"type": kind, **out})
        elif kind == "close":
            self._close_local(uuid.UUID(message["conn"]), int(message["code"]))
        elif kind == WORKSPACE_DELETED:
            for conn in list(self.workspaces.get(workspace_id, ())):
                conn.send(
                    {
                        "type": "event",
                        "id": None,
                        "kind": WORKSPACE_DELETED,
                        "by": message.get("by"),
                        "mine": conn.client_id is not None and message.get("c") == conn.client_id,
                        "data": {"id": str(workspace_id)},
                    }
                )
                conn.close(NO_ACCESS)

    def _close_local(self, connection_id: uuid.UUID, code: int) -> None:
        conn = self.connections.get(connection_id)
        if conn is not None:
            conn.close(code)

    # --- Delivering events ----------------------------------------------------------------

    def _schedule_fetch(self, workspace_id: uuid.UUID) -> None:
        """Reads and sends the workspace's new events; notifications that
        arrive meanwhile collapse into one more read."""
        if workspace_id in self._fetching:
            self._dirty.add(workspace_id)
        else:
            self._fetching[workspace_id] = asyncio.create_task(self._fetch(workspace_id))

    async def _fetch(self, workspace_id: uuid.UUID) -> None:
        try:
            while True:
                self._dirty.discard(workspace_id)
                conns = self.workspaces.get(workspace_id)
                if not conns:
                    return
                rows = await anyio.to_thread.run_sync(
                    self._events_after, workspace_id, min(c.cursor for c in conns)
                )
                for row in rows:
                    self._deliver(workspace_id, row)
                if len(rows) == FETCH_BATCH:
                    continue
                if workspace_id not in self._dirty:
                    return
        except Exception:
            logger.exception("Live hub: could not deliver events of workspace %s", workspace_id)
        finally:
            self._fetching.pop(workspace_id, None)
            if workspace_id in self._dirty:  # a notification came while failing: try again
                self._dirty.discard(workspace_id)
                self._schedule_fetch(workspace_id)

    def _deliver(self, workspace_id: uuid.UUID, event: LiveEvent) -> None:
        assert event.id is not None
        for conn in list(self.workspaces.get(workspace_id, ())):
            if event.id <= conn.cursor:
                continue
            conn.cursor = event.id
            conn.send(self._event_message(conn, event))
            target = event.data.get("user_id") if event.kind in (MEMBER_REMOVED, MEMBER_UPDATED) else None
            if target != str(conn.user_id):
                continue
            if event.kind == MEMBER_REMOVED:
                conn.close(REMOVED)
            else:
                conn.identity.role = event.data["role"]
                conn.send({"type": "access", "role": conn.identity.role})

    @staticmethod
    def _event_message(conn: Connection, event: LiveEvent) -> dict[str, Any]:
        return {
            "type": "event",
            "id": event.id,
            "kind": event.kind,
            "by": str(event.actor_user_id) if event.actor_user_id else None,
            "mine": conn.client_id is not None and event.client_id == conn.client_id,
            "data": event.data,
        }

    # --- Housekeeping -------------------------------------------------------------------------

    async def _housekeeping(self) -> None:
        """Every heartbeat: mark this worker's connections alive. Every
        recheck: close sockets whose token expired (without a fresh one), whose
        session ended or whose membership is gone."""
        last_check = time.monotonic()
        while True:
            await asyncio.sleep(self.heartbeat_seconds)
            try:
                conns = list(self.connections.values())
                if conns:
                    await anyio.to_thread.run_sync(self._touch_connections, [c.id for c in conns])
                if time.monotonic() - last_check < self.recheck_seconds:
                    continue
                last_check = time.monotonic()
                now = utcnow()
                for conn in conns:
                    if conn.identity.token_expires_at <= now:
                        conn.close(AUTH_FAILED)
                open_conns = [c for c in conns if not c.closing]
                if open_conns:
                    refused = await anyio.to_thread.run_sync(self._still_allowed, open_conns)
                    for connection_id, code in refused.items():
                        self._close_local(connection_id, code)
            except Exception:
                logger.exception("Live hub housekeeping failed")

    # --- Messages -----------------------------------------------------------------------------

    @staticmethod
    def _presence(conn: Connection, action: str, topic_id: uuid.UUID | None) -> dict[str, Any]:
        return {
            "w": str(conn.workspace_id),
            "x": "presence",
            "action": action,
            "connection_id": str(conn.id),
            "user_id": str(conn.user_id),
            "full_name": conn.identity.full_name,
            "color": conn.identity.color,
            "selected_topic_id": str(topic_id) if topic_id else None,
        }



def _holder(user_id: uuid.UUID, connection_id: uuid.UUID, expires_at: datetime) -> dict[str, Any]:
    return {"user_id": str(user_id), "connection_id": str(connection_id), "expires_at": locks.timestamp(expires_at)}


def listen_dsn(database: str | None = None) -> str:
    """libpq connection string for the LISTEN connection (psycopg, not SQLAlchemy)."""
    url = settings.database_url(database)
    return psycopg.conninfo.make_conninfo(
        host=url.host or "",
        port=str(url.port or 5432),
        dbname=url.database or "",
        user=url.username or "",
        password=url.password or "",  # type: ignore[arg-type]
        options="-c timezone=utc",
    )

