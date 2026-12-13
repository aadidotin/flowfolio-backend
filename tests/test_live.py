"""Live updates over WebSockets (docs/Collaboration_Design.md §6, §11).

These tests commit for real (NOTIFY is only delivered on commit), so they use
their own app wired to the test database without the usual outer transaction,
and empty every table afterwards.
"""

import json
import uuid
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlmodel import Session, SQLModel, col
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from app.core.config import settings
from app.core.database import get_session, get_session_factory
from app.core.models import utcnow
from app.core.storage import LocalStorage, get_storage
from app.main import create_app
from app.maintenance import purge_live_data
from app.modules.live.events import publish
from app.modules.live.hub import Connection, Hub, Identity, listen_dsn
from tests.conftest import DEFAULT_PASSWORD, TEST_DATABASE_NAME, bearer, last_code

WS = "/api/v1/workspaces"
OPEN: list[Any] = []  # the sockets tests opened (WebSocketTestSession)
ORIGIN = {"origin": "http://localhost:5173"}


@pytest.fixture
def live_app(engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[FastAPI, None, None]:
    monkeypatch.setattr(settings, "LIVE_HUB", True)
    monkeypatch.setattr(settings, "CORS_ORIGINS", ["http://localhost:5173"])
    application = create_app()

    def session() -> Generator[Session, None, None]:
        with Session(engine) as s:
            yield s

    storage = LocalStorage(tmp_path / "upload")
    application.dependency_overrides[get_session] = session
    application.dependency_overrides[get_storage] = lambda: storage
    application.dependency_overrides[get_session_factory] = lambda: lambda: Session(engine)
    application.state.live_hub_factory = lambda: Hub(
        lambda: Session(engine), listen_dsn(TEST_DATABASE_NAME), heartbeat_seconds=0.1, recheck_seconds=0.2
    )
    yield application
    tables = ", ".join(f'"{t.name}"' for t in SQLModel.metadata.sorted_tables)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))


@pytest.fixture
def client(live_app: FastAPI) -> Generator[TestClient, None, None]:
    with TestClient(live_app) as test_client:
        yield test_client
        while OPEN:  # sockets a failed test left open would hold up the shutdown
            close(OPEN.pop())


def person(client: TestClient, engine: Engine, name: str) -> SimpleNamespace:
    address = f"{name.lower()}@example.com"
    response = client.post("/api/v1/auth/register", json={"email": address, "password": DEFAULT_PASSWORD, "full_name": name})
    assert response.status_code == 202, response.text
    confirmed = client.post(
        "/api/v1/auth/register/confirm",
        json={"signup_ticket": response.json()["signup_ticket"], "code": last_code(address)},
    )
    assert confirmed.status_code == 201, confirmed.text
    tokens = client.post("/api/v1/auth/login", data={"username": address, "password": DEFAULT_PASSWORD}).json()
    me = client.get("/api/v1/users/me", headers=bearer(tokens["access_token"])).json()
    return SimpleNamespace(
        id=me["id"], email=address, token=tokens["access_token"], refresh=tokens["refresh_token"],
        headers=bearer(tokens["access_token"]),
    )


@pytest.fixture
def team(client: TestClient, engine: Engine) -> SimpleNamespace:
    """ada owns a workspace with one topic and a note; bob edits; cy views; dan is an outsider."""
    ada, bob, cy, dan = (person(client, engine, n) for n in ("Ada", "Bob", "Cy", "Dan"))
    ws = client.post(WS, json={"name": "Live"}, headers=ada.headers).json()
    for who, role in ((bob, "editor"), (cy, "viewer")):
        url = client.post(f"{WS}/{ws['id']}/invites", json={"email": who.email, "role": role}, headers=ada.headers).json()["invite_url"]
        assert client.post(f"/api/v1/invites/{url.rsplit('/', 1)[1]}/accept", headers=who.headers).status_code == 200
    root = ws["root_topic_id"]
    note = client.post(f"/api/v1/topics/{root}/notes", json={"title": "N"}, headers=ada.headers).json()
    return SimpleNamespace(ada=ada, bob=bob, cy=cy, dan=dan, ws=ws, root=root, note=note)


def last_event_id(client: TestClient, who: SimpleNamespace, ws: dict) -> int | None:  # type: ignore[type-arg]
    return client.get(f"{WS}/{ws['id']}", headers=who.headers).json()["last_event_id"]


def connect(client: TestClient, ws: dict, who: SimpleNamespace, *, client_id: str = "tab", since: Any = None) -> WebSocketTestSession:  # type: ignore[type-arg]
    socket = client.websocket_connect(f"{WS}/{ws['id']}/live", headers=ORIGIN)
    socket.__enter__()
    OPEN.append(socket)
    socket.send_json({"type": "auth", "token": who.token, "client_id": client_id, "since": since})
    return socket


def recv(socket: WebSocketTestSession, timeout: float = 5) -> dict[str, Any]:
    """The next message; {"closed": code} once the server closes the socket."""

    async def receive() -> Any:
        with anyio.fail_after(timeout):
            return await socket._send_rx.receive()

    try:
        message = socket.portal.call(receive)
    except anyio.ClosedResourceError:  # the endpoint ended: surface its error, if any
        socket.__exit__(None, None, None)
        raise
    if message["type"] == "websocket.close":
        return {"closed": message.get("code")}
    return json.loads(message["text"])


def recv_until(socket: WebSocketTestSession, match: Any, timeout: float = 5) -> dict[str, Any]:
    """Skips messages (presence etc.) until one matches."""
    while True:
        message = recv(socket, timeout)
        if match(message):
            return message


def silent(socket: WebSocketTestSession, seconds: float = 0.4, ignore: tuple[str, ...] = ("presence",)) -> bool:
    """No (non-ignored) message arrives for a while."""
    try:
        while True:
            message = recv(socket, seconds)
            if message.get("type") not in ignore:
                return False
    except TimeoutError:
        return True


def close(socket: WebSocketTestSession) -> None:
    if socket in OPEN:
        OPEN.remove(socket)
    try:
        socket.__exit__(None, None, None)
    except Exception:
        pass


def event(kind: str):  # type: ignore[no-untyped-def]
    return lambda m: m.get("type") == "event" and m.get("kind") == kind


# --- Connecting ----------------------------------------------------------------------------------------------------------


def test_ready_and_presence(client: TestClient, team) -> None:  # type: ignore[no-untyped-def]
    a = connect(client, team.ws, team.ada, client_id="ada-tab")
    ready = recv(a)
    assert ready["type"] == "ready" and ready["role"] == "owner" and ready["color"] == 0 and ready["resync"] is False
    assert ready["last_event_id"] == last_event_id(client, team.ada, team.ws)
    assert [p["full_name"] for p in ready["presence"]] == ["Ada"] and ready["locks"] == []
    b = connect(client, team.ws, team.bob)
    ready_b = recv(b)
    assert [p["full_name"] for p in ready_b["presence"]] == ["Ada", "Bob"]
    joined = recv_until(a, lambda m: m.get("type") == "presence" and m["user_id"] == team.bob.id)
    assert joined["action"] == "join" and joined["color"] == 1
    b.send_json({"type": "select", "topic_id": team.root})
    selected = recv_until(a, lambda m: m.get("type") == "presence" and m["action"] == "select")
    assert selected["selected_topic_id"] == team.root
    close(b)
    left = recv_until(a, lambda m: m.get("type") == "presence" and m["action"] == "leave")
    assert left["user_id"] == team.bob.id
    close(a)


def test_wrong_origin_is_refused(client: TestClient, team) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"{WS}/{team.ws['id']}/live", headers={"origin": "https://evil.example"}):
            pass


def test_auth_failures(client: TestClient, team) -> None:  # type: ignore[no-untyped-def]
    for first in ({"type": "auth", "token": "nope"}, {"type": "select"}, "hello"):
        socket = client.websocket_connect(f"{WS}/{team.ws['id']}/live", headers=ORIGIN)
        socket.__enter__()
        socket.send_text(json.dumps(first))
        assert recv(socket) == {"closed": 4401}
        close(socket)
    outsider = connect(client, team.ws, team.dan)
    assert recv(outsider) == {"closed": 4404}
    close(outsider)


# --- Events --------------------------------------------------------------------------------------------------------------


def test_rest_changes_reach_others_and_come_back_as_mine(client: TestClient, team) -> None:  # type: ignore[no-untyped-def]
    a, b = connect(client, team.ws, team.ada, client_id="ada-tab"), connect(client, team.ws, team.bob, client_id="bob-tab")
    recv(a), recv(b)
    response = client.patch(
        f"/api/v1/topics/{team.root}", json={"title": "Renamed"}, headers={**team.bob.headers, "X-Client-Id": "bob-tab"}
    )
    assert response.status_code == 200
    theirs = recv_until(a, event("topic.upserted"))
    assert theirs["mine"] is False and theirs["by"] == team.bob.id
    (item,) = theirs["data"]["items"]
    assert item["title"] == "Renamed" and item["updated_by"] == team.bob.id and "is_collapsed" not in item
    mine = recv_until(b, event("topic.upserted"))
    assert mine["mine"] is True and mine["id"] == theirs["id"]
    close(a), close(b)


def test_events_carry_the_rest_representation(client: TestClient, team) -> None:  # type: ignore[no-untyped-def]
    a = connect(client, team.ws, team.ada)
    recv(a)
    child = client.post(f"{WS}/{team.ws['id']}/topics", json={"title": "C", "parent_id": team.root}, headers=team.bob.headers).json()
    assert recv_until(a, event("topic.upserted"))["data"]["items"][0]["id"] == child["id"]
    note = client.post(f"/api/v1/topics/{child['id']}/notes", json={"title": "Plan"}, headers=team.bob.headers).json()
    assert recv_until(a, event("note.upserted"))["data"] == note
    counted = recv_until(a, event("topic.upserted"))["data"]["items"][0]
    assert counted["id"] == child["id"] and counted["note_count"] == 1
    client.delete(f"/api/v1/topics/{child['id']}", headers=team.bob.headers)
    assert recv_until(a, event("topic.deleted"))["data"] == {"ids": [child["id"]]}
    client.patch(f"{WS}/{team.ws['id']}", json={"name": "New name", "is_starred": True}, headers=team.bob.headers)
    updated = recv_until(a, event("workspace.updated"))["data"]
    assert updated["name"] == "New name" and "is_starred" not in updated
    # Personal changes are nobody else's business.
    client.patch(f"{WS}/{team.ws['id']}", json={"is_archived": True}, headers=team.bob.headers)
    client.patch(f"/api/v1/topics/{team.root}", json={"is_collapsed": True}, headers=team.bob.headers)
    assert silent(a)
    close(a)


def test_refused_change_sends_nothing(client: TestClient, team) -> None:  # type: ignore[no-untyped-def]
    a = connect(client, team.ws, team.ada)
    recv(a)
    url = f"/api/v1/notes/{team.note['id']}"
    assert client.patch(url, json={"title": "x", "base_version": 99}, headers=team.bob.headers).status_code == 409
    assert silent(a)
    close(a)


def test_reconnect_catches_up(client: TestClient, team) -> None:  # type: ignore[no-untyped-def]
    since = last_event_id(client, team.ada, team.ws)
    for title in ("One", "Two"):
        client.patch(f"/api/v1/topics/{team.root}", json={"title": title}, headers=team.bob.headers)
    a = connect(client, team.ws, team.ada, since=since)
    ready = recv(a)
    assert ready["resync"] is False
    missed = [recv(a), recv(a)]
    assert [m["data"]["items"][0]["title"] for m in missed] == ["One", "Two"]
    assert missed[-1]["id"] == ready["last_event_id"]
    close(a)


def test_too_far_behind_means_resync(client: TestClient, team, engine: Engine) -> None:  # type: ignore[no-untyped-def]
    since = last_event_id(client, team.ada, team.ws)
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO live_events (workspace_id, kind, data, created_at) SELECT :w, 'resync', '{}', now() FROM generate_series(1, 501)"),
            {"w": team.ws["id"]},
        )
    a = connect(client, team.ws, team.ada, since=since)
    assert recv(a)["resync"] is True
    close(a)
    # Old events (past the retention) also mean resync.
    since = last_event_id(client, team.ada, team.ws)
    client.patch(f"/api/v1/topics/{team.root}", json={"title": "Late"}, headers=team.bob.headers)
    with engine.begin() as conn:
        conn.execute(text("UPDATE live_events SET created_at = now() - interval '25 hours' WHERE id > :s"), {"s": since})
    a = connect(client, team.ws, team.ada, since=since)
    assert recv(a)["resync"] is True
    close(a)


def test_copy_into_workspace_sends_resync(client: TestClient, team) -> None:  # type: ignore[no-untyped-def]
    a = connect(client, team.ws, team.ada)
    recv(a)
    response = client.post(f"{WS}/{team.ws['id']}/topics/copy", json={"source_topic_ids": [team.root]}, headers=team.bob.headers)
    assert response.status_code == 201, response.text
    assert recv_until(a, event("resync"))["data"] == {}
    close(a)


# --- Membership --------------------------------------------------------------------------------------------------------


def test_removed_member_is_told_then_disconnected(client: TestClient, team) -> None:  # type: ignore[no-untyped-def]
    a, b = connect(client, team.ws, team.ada), connect(client, team.ws, team.bob)
    recv(a), recv(b)
    assert client.delete(f"{WS}/{team.ws['id']}/members/{team.bob.id}", headers=team.ada.headers).status_code == 204
    assert recv_until(b, event("member.removed"))["data"] == {"user_id": team.bob.id}
    assert recv_until(b, lambda m: "closed" in m) == {"closed": 4403}
    assert recv_until(a, event("member.removed"))["data"] == {"user_id": team.bob.id}
    close(a), close(b)


def test_role_change_sends_access(client: TestClient, team) -> None:  # type: ignore[no-untyped-def]
    a, b = connect(client, team.ws, team.ada), connect(client, team.ws, team.bob)
    recv(a), recv(b)
    b.send_json({"type": "lock", "note_id": team.note["id"]})
    assert recv_until(b, lambda m: m.get("type") == "lock.result")["ok"] is True
    recv_until(a, lambda m: m.get("type") == "lock")
    client.patch(f"{WS}/{team.ws['id']}/members/{team.bob.id}", json={"role": "viewer"}, headers=team.ada.headers)
    assert recv_until(b, event("member.updated"))["data"]["role"] == "viewer"
    assert recv_until(b, lambda m: m.get("type") == "access") == {"type": "access", "role": "viewer"}
    b.send_json({"type": "lock", "note_id": team.note["id"]})  # viewers can't lock
    assert recv_until(b, lambda m: m.get("type") == "lock.result")["ok"] is False
    # A viewer can't hold a lock: the one they had is released, and everyone is told.
    assert recv_until(a, lambda m: m.get("type") == "lock")["holder"] is None
    close(a), close(b)


def test_joining_member_is_announced(client: TestClient, team, engine: Engine) -> None:  # type: ignore[no-untyped-def]
    client.delete(f"{WS}/{team.ws['id']}/members/{team.cy.id}", headers=team.ada.headers)
    a = connect(client, team.ws, team.ada)
    recv(a)
    url = client.post(f"{WS}/{team.ws['id']}/invites", json={"email": team.dan.email, "role": "viewer"}, headers=team.ada.headers).json()["invite_url"]
    joined = client.post(f"/api/v1/invites/{url.rsplit('/', 1)[1]}/accept", headers=team.dan.headers).json()
    added = recv_until(a, event("member.added"))
    assert added["data"]["full_name"] == "Dan" and added["data"]["role"] == "viewer"
    assert joined["last_event_id"] == added["id"]  # the newcomer's socket starts after it
    close(a)


def test_deleted_workspace_closes_sockets(client: TestClient, team) -> None:  # type: ignore[no-untyped-def]
    b = connect(client, team.ws, team.bob)
    recv(b)
    assert client.delete(f"{WS}/{team.ws['id']}", headers=team.ada.headers).status_code == 204
    deleted = recv_until(b, event("workspace.deleted"))
    assert deleted["data"] == {"id": team.ws["id"]} and deleted["by"] == team.ada.id
    assert recv_until(b, lambda m: "closed" in m) == {"closed": 4404}
    close(b)


def test_signed_out_socket_is_closed(client: TestClient, team) -> None:  # type: ignore[no-untyped-def]
    b = connect(client, team.ws, team.bob)
    recv(b)
    assert client.post("/api/v1/auth/logout", json={"refresh_token": team.bob.refresh}).status_code == 204
    assert recv_until(b, lambda m: "closed" in m) == {"closed": 4401}
    close(b)


def test_at_most_five_tabs(client: TestClient, team) -> None:  # type: ignore[no-untyped-def]
    sockets = []
    for i in range(5):
        sockets.append(connect(client, team.ws, team.bob, client_id=f"tab{i}"))
        recv(sockets[-1])
    sixth = connect(client, team.ws, team.bob, client_id="tab5")
    assert recv(sixth)["type"] == "ready"
    assert recv_until(sockets[0], lambda m: "closed" in m) == {"closed": 4409}
    for socket in [*sockets, sixth]:
        close(socket)


def test_oversized_and_unknown_messages_are_ignored(client: TestClient, team) -> None:  # type: ignore[no-untyped-def]
    a = connect(client, team.ws, team.ada)
    recv(a)
    a.send_text("x" * 5000)
    a.send_json({"type": "dance"})
    a.send_json({"type": "lock", "note_id": "not-a-uuid"})
    a.send_json({"type": "lock", "note_id": team.note["id"]})
    assert recv_until(a, lambda m: m.get("type") == "lock.result")["ok"] is True
    close(a)


# --- Note locks ----------------------------------------------------------------------------------------------------------


def test_note_locks(client: TestClient, team, engine: Engine) -> None:  # type: ignore[no-untyped-def]
    note_id, url = team.note["id"], f"/api/v1/notes/{team.note['id']}"
    a, b = connect(client, team.ws, team.ada), connect(client, team.ws, team.bob)
    recv(a), recv(b)
    b.send_json({"type": "lock", "note_id": note_id})
    granted = recv_until(b, lambda m: m.get("type") == "lock.result")
    assert granted["ok"] is True and granted["holder"]["user_id"] == team.bob.id
    seen = recv_until(a, lambda m: m.get("type") == "lock")
    assert seen["note_id"] == note_id and seen["topic_id"] == team.root and seen["holder"]["user_id"] == team.bob.id
    # Someone else: refused, over the socket and over REST.
    a.send_json({"type": "lock", "note_id": note_id})
    refused = recv_until(a, lambda m: m.get("type") == "lock.result")
    assert refused["ok"] is False and refused["holder"]["user_id"] == team.bob.id
    response = client.patch(url, json={"title": "Ada's"}, headers=team.ada.headers)
    assert response.status_code == 409 and response.json()["data"]["code"] == "note_locked"
    assert response.json()["data"]["holder"]["full_name"] == "Bob"
    assert client.delete(url, headers=team.ada.headers).status_code == 409
    # The holder saves freely and renews.
    assert client.patch(url, json={"title": "Bob's"}, headers=team.bob.headers).status_code == 200
    b.send_json({"type": "renew", "note_id": note_id})
    assert recv_until(b, lambda m: m.get("type") == "lock.result")["ok"] is True
    # Released: everyone is told, and Ada can take it.
    b.send_json({"type": "unlock", "note_id": note_id})
    assert recv_until(a, lambda m: m.get("type") == "lock" and m["holder"] is None)["note_id"] == note_id
    a.send_json({"type": "lock", "note_id": note_id})
    assert recv_until(a, lambda m: m.get("type") == "lock.result")["ok"] is True
    taken = recv_until(b, lambda m: m.get("type") == "lock" and (m["holder"] or {}).get("user_id") == team.ada.id)
    # Ada's tab closes: the lock lapses after a short grace (saves in flight still pass).
    close(a)
    shortened = recv_until(b, lambda m: m.get("type") == "lock")
    assert shortened["holder"]["user_id"] == team.ada.id and shortened["holder"]["expires_at"] < taken["holder"]["expires_at"]
    with engine.begin() as conn:
        assert conn.execute(text("SELECT expires_at < now() + interval '11 seconds' FROM note_locks")).scalar_one()
        conn.execute(text("UPDATE note_locks SET expires_at = now() - interval '1 second'"))
    assert client.patch(url, json={"title": "Bob again"}, headers=team.bob.headers).status_code == 200
    close(b)


def test_same_person_takes_over_their_lock_in_another_tab(client: TestClient, team) -> None:  # type: ignore[no-untyped-def]
    first, second = connect(client, team.ws, team.bob, client_id="t1"), connect(client, team.ws, team.bob, client_id="t2")
    recv(first), recv(second)
    first.send_json({"type": "lock", "note_id": team.note["id"]})
    assert recv_until(first, lambda m: m.get("type") == "lock.result")["ok"] is True
    second.send_json({"type": "lock", "note_id": team.note["id"]})
    assert recv_until(second, lambda m: m.get("type") == "lock.result")["ok"] is True
    close(first), close(second)


# --- The hub --------------------------------------------------------------------------------------------------------------


def test_a_second_worker_hears_the_same_events(client: TestClient, team, engine: Engine) -> None:  # type: ignore[no-untyped-def]
    """Another hub (its own LISTEN connection, like another worker process) gets every event."""
    other = Hub(lambda: Session(engine), listen_dsn(TEST_DATABASE_NAME), heartbeat_seconds=60)
    portal = client.portal
    assert portal is not None
    portal.call(other.start)
    identity = Identity(uuid.UUID(team.cy.id), uuid.uuid4(), "Cy", "viewer", 2, utcnow())
    conn = Connection(websocket=None, workspace_id=uuid.UUID(team.ws["id"]), identity=identity, client_id=None)  # type: ignore[arg-type]
    try:
        portal.call(other.register, conn, None)
        client.patch(f"/api/v1/topics/{team.root}", json={"title": "Fan-out"}, headers=team.bob.headers)

        async def next_event() -> Any:
            with anyio.fail_after(5):
                while True:
                    message = await conn.queue.get()
                    if isinstance(message, dict) and message.get("type") == "event":
                        return message

        assert portal.call(next_event)["data"]["items"][0]["title"] == "Fan-out"
    finally:
        portal.call(other.unregister, conn)
        portal.call(other.stop)


def test_a_slow_socket_is_closed_not_waited_for() -> None:
    identity = Identity(uuid.uuid4(), uuid.uuid4(), "X", "viewer", 0, utcnow())

    async def scenario() -> list[Any]:
        conn = Connection(websocket=None, workspace_id=uuid.uuid4(), identity=identity, client_id=None)  # type: ignore[arg-type]
        for i in range(1001):
            conn.send({"n": i})
        conn.send({"n": "late"})
        return [conn.closing, conn.queue.qsize(), conn.queue.get_nowait()]

    assert anyio.run(scenario) == [True, 1, 1013]


def test_maintenance_purges_old_live_data(client: TestClient, team, engine: Engine) -> None:  # type: ignore[no-untyped-def]
    a = connect(client, team.ws, team.ada)
    recv(a)
    a.send_json({"type": "lock", "note_id": team.note["id"]})
    recv_until(a, lambda m: m.get("type") == "lock.result")
    with Session(engine) as s:
        assert purge_live_data(s) == {"live_events": 0, "live_connections": 0, "note_locks": 0}
        s.execute(text("UPDATE live_events SET created_at = now() - interval '25 hours' WHERE id = (SELECT min(id) FROM live_events)"))
        s.execute(text("INSERT INTO live_connections (id, workspace_id, user_id, connected_at, last_seen_at) "
                       "VALUES (gen_random_uuid(), :w, :u, now() - interval '2 hours', now() - interval '2 hours')"),
                  {"w": team.ws["id"], "u": team.bob.id})
        s.execute(text("UPDATE note_locks SET expires_at = now() - interval '1 second'"))
        s.commit()
        assert purge_live_data(s) == {"live_events": 1, "live_connections": 1, "note_locks": 1}
    close(a)


def test_rolled_back_event_is_never_sent(client: TestClient, team, engine: Engine) -> None:  # type: ignore[no-untyped-def]
    a = connect(client, team.ws, team.ada)
    ready = recv(a)
    with Session(engine) as s:
        publish(s, uuid.UUID(team.ws["id"]), "topic.upserted", {"items": []}, actor=uuid.UUID(team.bob.id))
        s.rollback()  # e.g. the commit failed after publishing
    assert silent(a)
    assert last_event_id(client, team.ada, team.ws) == ready["last_event_id"]
    close(a)
