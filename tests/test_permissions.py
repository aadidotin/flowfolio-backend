"""Walks every route of the app (from its OpenAPI document), so new routes are
covered automatically (docs/Collaboration_Design.md §11):

- a non-member gets 404 on every workspace route;
- a viewer can read, and gets 403 role_required on every write except their own
  view of the workspace (open, viewport).

A new write route needs a valid body in PAYLOADS (else it fails with 422 here).
"""

import re
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_members import WS, join

# Reachable without signing in, or about the caller's own session/profile.
ACCOUNT_ROUTES = {
    ("GET", "/api/v1/health"),
    ("POST", "/api/v1/auth/register"),
    ("POST", "/api/v1/auth/register/confirm"),
    ("POST", "/api/v1/auth/register/resend"),
    ("POST", "/api/v1/auth/login"),
    ("POST", "/api/v1/auth/refresh"),
    ("POST", "/api/v1/auth/logout"),
    ("GET", "/api/v1/users/me"),
    ("GET", "/api/v1/invites/{token}"),
}
# Not about one workspace: the caller's own account, lists, creating a new one.
NOT_WORKSPACE_ROUTES = ACCOUNT_ROUTES | {
    ("PATCH", "/api/v1/users/me"),
    ("GET", "/api/v1/templates"),
    ("GET", "/api/v1/workspaces"),
    ("POST", "/api/v1/workspaces"),
    ("GET", "/api/v1/tags"),
    ("GET", "/api/v1/search"),
    ("POST", "/api/v1/invites/{token}/accept"),
}
# Writes a viewer may make: their own view of the workspace.
VIEWER_WRITES = {
    ("POST", "/api/v1/workspaces/{workspace_id}/open"),
    ("PUT", "/api/v1/workspaces/{workspace_id}/canvas/viewport"),
}
# Owner-only routes: an editor gets 403 too.
OWNER_ONLY = {
    ("DELETE", "/api/v1/workspaces/{workspace_id}"),
    ("PATCH", "/api/v1/workspaces/{workspace_id}/members/{user_id}"),
    ("DELETE", "/api/v1/workspaces/{workspace_id}/members/{user_id}"),
    ("POST", "/api/v1/workspaces/{workspace_id}/invites"),
    ("POST", "/api/v1/workspaces/{workspace_id}/invites/{invite_id}/resend"),
    ("DELETE", "/api/v1/workspaces/{workspace_id}/invites/{invite_id}"),
}


def payloads(ids: SimpleNamespace) -> dict[tuple[str, str], dict]:  # type: ignore[type-arg]
    position = {"topic_id": ids.topic_id, "position_x": 1, "position_y": 2}
    return {
        ("PATCH", "/api/v1/workspaces/{workspace_id}"): {"json": {"name": "x"}},
        ("PATCH", "/api/v1/workspaces/{workspace_id}/members/{user_id}"): {"json": {"role": "viewer"}},
        ("POST", "/api/v1/workspaces/{workspace_id}/invites"): {"json": {"email": "new@example.com", "role": "viewer"}},
        ("POST", "/api/v1/workspaces/{workspace_id}/topics"): {"json": {"title": "x"}},
        ("POST", "/api/v1/workspaces/{workspace_id}/topics/copy"): {"json": {"source_topic_ids": [ids.topic_id]}},
        ("PATCH", "/api/v1/topics/{topic_id}"): {"json": {"title": "x"}},
        ("PATCH", "/api/v1/topics/{topic_id}/move"): {"json": {"parent_id": ids.root_id, "index": 0}},
        ("POST", "/api/v1/workspaces/{workspace_id}/relationships"): {
            "json": {"source_topic_id": ids.topic_id, "target_topic_id": ids.root_id, "relationship_type": "uses"}
        },
        ("PATCH", "/api/v1/relationships/{relationship_id}"): {"json": {"label": "x"}},
        ("POST", "/api/v1/topics/{topic_id}/notes"): {"json": {"title": "x"}},
        ("PATCH", "/api/v1/notes/{note_id}"): {"json": {"title": "x"}},
        ("POST", "/api/v1/workspaces/{workspace_id}/tags"): {"json": {"name": "new"}},
        ("PUT", "/api/v1/topics/{topic_id}/tags"): {"json": {"tag_ids": []}},
        ("PATCH", "/api/v1/tags/{tag_id}"): {"json": {"name": "y"}},
        ("POST", "/api/v1/topics/{topic_id}/attachments"): {"json": {"kind": "link", "value": "https://example.com/x"}},
        ("POST", "/api/v1/topics/{topic_id}/attachments/upload"): {"files": {"file": ("a.txt", b"hello", "text/plain")}},
        ("PATCH", "/api/v1/attachments/{attachment_id}"): {"json": {"title": "x"}},
        ("PATCH", "/api/v1/workspaces/{workspace_id}/canvas/positions"): {"json": {"positions": [position]}},
        ("PUT", "/api/v1/workspaces/{workspace_id}/canvas/viewport"): {"json": {"x": 1, "y": 2, "zoom": 1}},
    }


def routes(app: FastAPI) -> list[tuple[str, str]]:
    return [(method.upper(), path) for path, ops in app.openapi()["paths"].items() for method in ops]


def fill(path: str, ids: SimpleNamespace) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: str(getattr(ids, m.group(1))), path)


@pytest.fixture
def shared(client: TestClient, auth_headers):  # type: ignore[no-untyped-def]
    """A workspace with one of everything; ada owns it, bob edits, cy views, dan is an outsider."""
    ada, bob, cy, dan = (auth_headers(f"{n}@example.com", n.title()) for n in ("ada", "bob", "cy", "dan"))
    ws = client.post(WS, json={"name": "Shared"}, headers=ada).json()
    root_id = ws["root_topic_id"]
    topic = client.post(f"{WS}/{ws['id']}/topics", json={"title": "T", "parent_id": root_id}, headers=ada).json()
    note = client.post(f"/api/v1/topics/{topic['id']}/notes", json={"title": "N"}, headers=ada).json()
    relationship = client.post(
        f"{WS}/{ws['id']}/relationships", json={"source_topic_id": root_id, "target_topic_id": topic["id"]}, headers=ada
    ).json()
    tag = client.post(f"{WS}/{ws['id']}/tags", json={"name": "t"}, headers=ada).json()
    client.post(f"/api/v1/topics/{topic['id']}/tags/{tag['id']}", headers=ada)
    upload = client.post(
        f"/api/v1/topics/{topic['id']}/attachments/upload", files={"file": ("a.txt", b"hi", "text/plain")}, headers=ada
    ).json()
    join(client, ada, ws["id"], bob, "bob@example.com", "editor")
    join(client, ada, ws["id"], cy, "cy@example.com", "viewer")
    owner_id = client.get(f"{WS}/{ws['id']}/members", headers=ada).json()["members"][0]["user_id"]
    # The workspace is full, so invite routes get an unknown invite id: the role
    # check (403) and the membership check (404) come before the invite lookup.
    ids = SimpleNamespace(
        workspace_id=ws["id"],
        root_id=root_id,
        topic_id=topic["id"],
        note_id=note["id"],
        relationship_id=relationship["id"],
        tag_id=tag["id"],
        attachment_id=upload["id"],
        user_id=owner_id,
        invite_id="00000000-0000-0000-0000-000000000000",
        token="unused",
    )
    return SimpleNamespace(ada=ada, bob=bob, cy=cy, dan=dan, ids=ids)


def call(client: TestClient, method: str, path: str, headers: dict, ids: SimpleNamespace) -> object:  # type: ignore[type-arg]
    kwargs = payloads(ids).get((method, path), {})
    return client.request(method, fill(path, ids), headers=headers, **kwargs)


def test_outsider_gets_404_on_every_workspace_route(client: TestClient, app: FastAPI, shared) -> None:  # type: ignore[no-untyped-def]
    for method, path in routes(app):
        if (method, path) in NOT_WORKSPACE_ROUTES or not path.startswith("/api/v1/"):
            continue
        response = call(client, method, path, shared.dan, shared.ids)
        assert response.status_code == 404, (method, path, response.text)  # type: ignore[attr-defined]


def test_viewer_reads_everything_and_writes_nothing(client: TestClient, app: FastAPI, shared) -> None:  # type: ignore[no-untyped-def]
    writes = 0
    for method, path in routes(app):
        if (method, path) in NOT_WORKSPACE_ROUTES or not path.startswith("/api/v1/"):
            continue
        response = call(client, method, path, shared.cy, shared.ids)
        if method == "GET" or (method, path) in VIEWER_WRITES:
            assert response.status_code == 200, (method, path, response.text)  # type: ignore[attr-defined]
        else:
            assert response.status_code == 403, (method, path, response.text)  # type: ignore[attr-defined]
            needed = "owner" if (method, path) in OWNER_ONLY else "editor"
            assert response.json()["data"] == {"code": "role_required", "role": needed}, (method, path)  # type: ignore[attr-defined]
            writes += 1
    assert writes > 25


def test_editor_is_refused_only_owner_routes(client: TestClient, app: FastAPI, shared) -> None:  # type: ignore[no-untyped-def]
    for method, path in OWNER_ONLY:
        response = call(client, method, path, shared.bob, shared.ids)
        assert response.status_code == 403, (method, path, response.text)  # type: ignore[attr-defined]
        assert response.json()["data"] == {"code": "role_required", "role": "owner"}  # type: ignore[attr-defined]
    assert all(path in {p for _, p in routes(app)} for _, path in OWNER_ONLY | VIEWER_WRITES)


# Writes that tell nobody: personal, invites (nothing changes for members yet),
# a new workspace (duplicate), and deleting one (a plain NOTIFY: its event rows go with it).
NO_LIVE_EVENT = {
    ("POST", "/api/v1/workspaces/{workspace_id}/open"),
    ("PUT", "/api/v1/workspaces/{workspace_id}/canvas/viewport"),
    ("POST", "/api/v1/workspaces/{workspace_id}/duplicate"),
    ("POST", "/api/v1/workspaces/{workspace_id}/invites"),
    ("POST", "/api/v1/workspaces/{workspace_id}/invites/{invite_id}/resend"),
    ("DELETE", "/api/v1/workspaces/{workspace_id}/invites/{invite_id}"),
    ("DELETE", "/api/v1/workspaces/{workspace_id}"),
}
# Deletes run last, children before what they hang off.
DELETE_ORDER = ("attachments/", "relationships/", "topics/{topic_id}/tags/", "notes/", "members/", "v1/tags/", "topics/")


def test_every_shared_change_is_announced(client: TestClient, app: FastAPI, shared) -> None:  # type: ignore[no-untyped-def]
    """Each write a member makes produces a live event (docs/Collaboration_Design.md §6.4)."""
    ids = SimpleNamespace(**vars(shared.ids))
    ids.user_id = client.get(f"{WS}/{ids.workspace_id}/members", headers=shared.ada).json()["members"][1]["user_id"]
    ids.topic_id = client.post(f"{WS}/{ids.workspace_id}/topics", json={"title": "Fresh", "parent_id": ids.root_id}, headers=shared.ada).json()["id"]
    client.post(f"/api/v1/topics/{ids.topic_id}/tags/{ids.tag_id}", headers=shared.ada)  # for PUT …/tags to clear

    def order(route: tuple[str, str]) -> tuple[int, int]:
        method, path = route
        if method != "DELETE":
            return 0, 0
        return 1, next((i for i, part in enumerate(DELETE_ORDER) if part in path), len(DELETE_ORDER))

    writes = sorted(
        (r for r in routes(app) if r[0] != "GET" and r not in NOT_WORKSPACE_ROUTES and r[1].startswith("/api/v1/")),
        key=order,
    )
    checked = 0
    for method, path in writes:
        if (method, path) in NO_LIVE_EVENT:
            continue
        if path == "/api/v1/topics/{topic_id}/tags/{tag_id}" and method == "POST":
            client.delete(fill(path, ids), headers=shared.ada)  # so that adding it changes something
        before = client.get(f"{WS}/{ids.workspace_id}", headers=shared.ada).json()["last_event_id"]
        response = call(client, method, path, shared.ada, ids)
        assert response.status_code < 300, (method, path, response.text)  # type: ignore[attr-defined]
        after = client.get(f"{WS}/{ids.workspace_id}", headers=shared.ada).json()["last_event_id"]
        assert after is not None and after > (before or 0), (method, path)
        checked += 1
    assert checked > 20
