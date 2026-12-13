"""WS /api/v1/workspaces/{workspace_id}/live (docs/Collaboration_Design.md §6.1-6.3).

One socket per open workspace per browser tab. Changes are still saved over
REST; the socket only tells the others what changed, who is here, and who is
typing in which note.
"""

import asyncio
import json
import logging
import time
import uuid
from typing import Any

import anyio
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.core.config import settings
from app.middlewares.client_id import valid_client_id
from app.modules.live.hub import AUTH_FAILED, OVERLOADED, AuthFailure, Connection, Hub

router = APIRouter()
logger = logging.getLogger("app.live")

AUTH_TIMEOUT_SECONDS = 10
MAX_MESSAGE_BYTES = 4096
MAX_MESSAGES_PER_SECOND = 20


@router.websocket("/{workspace_id}/live")
async def live(websocket: WebSocket, workspace_id: uuid.UUID) -> None:
    hub: Hub | None = getattr(websocket.app.state, "live_hub", None)
    # Only our web app's pages may open sockets with a user's browser.
    if websocket.headers.get("origin") not in settings.CORS_ORIGINS:
        await websocket.close(code=1008)  # before accepting: the handshake is refused (403)
        return
    await websocket.accept()
    if hub is None:
        await websocket.close(code=OVERLOADED)
        return

    try:
        first = await asyncio.wait_for(_receive(websocket), AUTH_TIMEOUT_SECONDS)
    except (asyncio.TimeoutError, WebSocketDisconnect):
        await _close(websocket, AUTH_FAILED)
        return
    if not isinstance(first, dict) or first.get("type") != "auth" or not isinstance(first.get("token"), str):
        await _close(websocket, AUTH_FAILED)
        return
    since = first.get("since")
    since = since if isinstance(since, int) and not isinstance(since, bool) and since >= 0 else None
    try:
        identity = await anyio.to_thread.run_sync(hub.authenticate, first["token"], workspace_id)
    except AuthFailure as failure:
        await _close(websocket, failure.code)
        return

    conn = Connection(websocket, workspace_id, identity, valid_client_id(first.get("client_id")))
    writer = asyncio.create_task(hub.writer(conn))
    try:
        await hub.register(conn, since)
        await _serve(hub, conn, writer)
    except WebSocketDisconnect:
        pass
    finally:
        # Here the client has gone, or the writer has finished (the hub closed the socket).
        writer.cancel()
        try:
            await writer
        except (asyncio.CancelledError, Exception):  # e.g. the client went away mid-send
            pass
        await hub.unregister(conn)


async def _serve(hub: Hub, conn: Connection, writer: asyncio.Task[None]) -> None:
    window_start, count = time.monotonic(), 0
    while True:
        receive = asyncio.create_task(_receive(conn.websocket))
        done, _ = await asyncio.wait({receive, writer}, return_when=asyncio.FIRST_COMPLETED)
        if writer in done:  # the hub closed the socket (removed, overloaded, …)
            receive.cancel()
            return
        message = receive.result()
        now = time.monotonic()
        if now - window_start >= 1:
            window_start, count = now, 0
        count += 1
        if count > MAX_MESSAGES_PER_SECOND or not isinstance(message, dict):
            continue  # dropped
        try:
            await _handle(hub, conn, message)
        except AuthFailure as failure:
            conn.close(failure.code)
        except (ValueError, TypeError, KeyError):
            logger.debug("Ignoring a malformed live message from %s", conn.id)


async def _handle(hub: Hub, conn: Connection, message: dict[str, Any]) -> None:
    kind = message.get("type")
    if kind == "auth":
        await anyio.to_thread.run_sync(hub.refresh_identity, conn, str(message["token"]))
    elif kind == "select":
        raw = message.get("topic_id")
        topic_id = uuid.UUID(raw) if raw is not None else None
        await anyio.to_thread.run_sync(hub.select, conn, topic_id)
    elif kind in ("lock", "renew", "unlock"):
        result = await anyio.to_thread.run_sync(hub.lock, conn, uuid.UUID(message["note_id"]), kind)
        if result is not None:
            conn.send(result)


async def _receive(websocket: WebSocket) -> Any:
    """The next message as JSON (None if it isn't valid JSON or is too long)."""
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(message.get("code", 1000))
        raw = message.get("text")
        if raw is None:
            continue  # binary frames are ignored
        if len(raw) > MAX_MESSAGE_BYTES:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return None


async def _close(websocket: WebSocket, code: int) -> None:
    try:
        await websocket.close(code=code)
    except RuntimeError:
        pass
