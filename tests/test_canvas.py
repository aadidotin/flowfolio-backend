"""Canvas persistence: batch position saves and per-user viewports."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func
from sqlmodel import Session, select

from app.modules.user.model import User
from app.modules.workspace.model import WorkspaceViewport
from app.modules.workspace.repository import WorkspaceRepository

WS = "/api/v1/workspaces"
TOPICS = "/api/v1/topics"


@pytest.fixture
def ada(auth_headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return auth_headers("ada@example.com")


@pytest.fixture
def grace(auth_headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return auth_headers("grace@example.com")


def new_workspace(client: TestClient, headers: dict[str, str], name: str = "Map") -> dict:  # type: ignore[type-arg]
    response = client.post(WS, json={"name": name}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def ws(client: TestClient, ada: dict[str, str]) -> dict:  # type: ignore[type-arg]
    return new_workspace(client, ada)


@pytest.fixture
def topics(client: TestClient, ada: dict[str, str], ws: dict) -> list[dict]:  # type: ignore[type-arg]
    """Root plus two children."""
    children = [
        client.post(f"{WS}/{ws['id']}/topics", json={"parent_id": ws["root_topic_id"], "title": t}, headers=ada).json()
        for t in ("A", "B")
    ]
    root = client.get(f"{TOPICS}/{ws['root_topic_id']}", headers=ada).json()
    return [root, *children]


def save(client: TestClient, headers: dict[str, str], ws: dict, positions: list[tuple[str, float, float]]):  # type: ignore[no-untyped-def,type-arg]
    body = {"positions": [{"topic_id": t, "position_x": x, "position_y": y} for t, x, y in positions]}
    return client.patch(f"{WS}/{ws['id']}/canvas/positions", json=body, headers=headers)


def positions(client: TestClient, headers: dict[str, str], ws: dict) -> dict[str, tuple[float, float]]:  # type: ignore[type-arg]
    items = client.get(f"{WS}/{ws['id']}/topics", headers=headers).json()["items"]
    return {t["id"]: (t["position_x"], t["position_y"]) for t in items}


def get_ws(client: TestClient, headers: dict[str, str], ws: dict) -> dict:  # type: ignore[type-arg]
    return client.get(f"{WS}/{ws['id']}", headers=headers).json()


# --- Batch positions -------------------------------------------------------------------------------------


def test_batch_saves_all_positions(client: TestClient, ada: dict[str, str], ws: dict, topics: list[dict]) -> None:  # type: ignore[type-arg]
    root, a, b = topics
    response = save(client, ada, ws, [(root["id"], 0, 0), (a["id"], 250.5, -80), (b["id"], 250, 80)])
    assert (response.status_code, response.content) == (204, b"")
    assert positions(client, ada, ws) == {root["id"]: (0.0, 0.0), a["id"]: (250.5, -80.0), b["id"]: (250.0, 80.0)}


def test_batch_bumps_workspace_but_not_topics(client: TestClient, ada: dict[str, str], ws: dict, topics: list[dict]) -> None:  # type: ignore[type-arg]
    _, a, _ = topics
    ws_before = get_ws(client, ada, ws)["updated_at"]
    save(client, ada, ws, [(a["id"], 10, 10)])
    assert client.get(f"{TOPICS}/{a['id']}", headers=ada).json()["updated_at"] == a["updated_at"]
    assert get_ws(client, ada, ws)["updated_at"] > ws_before


def test_batch_with_unchanged_positions_changes_nothing(client: TestClient, ada: dict[str, str], ws: dict, topics: list[dict]) -> None:  # type: ignore[type-arg]
    _, a, _ = topics
    save(client, ada, ws, [(a["id"], 10, 10)])
    ws_before = get_ws(client, ada, ws)["updated_at"]
    assert save(client, ada, ws, [(a["id"], 10, 10)]).status_code == 204
    assert get_ws(client, ada, ws)["updated_at"] == ws_before


def test_batch_is_all_or_nothing(client: TestClient, ada: dict[str, str], ws: dict, topics: list[dict]) -> None:  # type: ignore[type-arg]
    _, a, b = topics
    other = new_workspace(client, ada, "Other")
    before = positions(client, ada, ws)
    response = save(client, ada, ws, [(a["id"], 1, 1), (other["root_topic_id"], 2, 2), (b["id"], 3, 3), (str(uuid.uuid4()), 4, 4)])
    assert response.status_code == 422
    assert [e["field"] for e in response.json()["errors"]] == ["positions.1.topic_id", "positions.3.topic_id"]
    assert positions(client, ada, ws) == before


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"positions": []}, "positions"),
        ({}, "positions"),
        ({"positions": [{"topic_id": "x", "position_x": 0, "position_y": 0}]}, "positions.0.topic_id"),
        ({"positions": [{"topic_id": str(uuid.uuid4()), "position_x": 1e12, "position_y": 0}]}, "positions.0.position_x"),
        ({"positions": [{"topic_id": str(uuid.uuid4()), "position_x": 0}]}, "positions.0.position_y"),
    ],
)
def test_batch_validation(client: TestClient, ada: dict[str, str], ws: dict, body: dict, field: str) -> None:  # type: ignore[type-arg]
    response = client.patch(f"{WS}/{ws['id']}/canvas/positions", json=body, headers=ada)
    assert response.status_code == 422
    assert [e["field"] for e in response.json()["errors"]] == [field]


def test_batch_rejects_duplicate_topics(client: TestClient, ada: dict[str, str], ws: dict, topics: list[dict]) -> None:  # type: ignore[type-arg]
    _, a, _ = topics
    response = save(client, ada, ws, [(a["id"], 1, 1), (a["id"], 2, 2)])
    assert response.status_code == 422
    assert [e["field"] for e in response.json()["errors"]] == ["positions"]


def test_batch_size_limit(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    too_many = [(str(uuid.uuid4()), 0, 0) for _ in range(5001)]
    assert save(client, ada, ws, too_many).status_code == 422


def test_batch_on_another_users_workspace(client: TestClient, ada: dict[str, str], grace: dict[str, str], ws: dict, topics: list[dict]) -> None:  # type: ignore[type-arg]
    _, a, _ = topics
    response = save(client, grace, ws, [(a["id"], 666, 666)])
    assert (response.status_code, response.json()) == (404, {"message": "Workspace not found"})
    # Nor via her own workspace: Ada's topic is "not in this workspace".
    graces = new_workspace(client, grace, "Grace's")
    assert save(client, grace, graces, [(a["id"], 666, 666)]).status_code == 422
    assert positions(client, ada, ws)[a["id"]] == (0.0, 0.0)


# --- Viewport --------------------------------------------------------------------------------------------------


def viewport_url(ws: dict) -> str:  # type: ignore[type-arg]
    return f"{WS}/{ws['id']}/canvas/viewport"


def test_viewport_is_null_until_saved(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    response = client.get(viewport_url(ws), headers=ada)
    assert (response.status_code, response.json()) == (200, None)


def test_viewport_save_and_overwrite(client: TestClient, ada: dict[str, str], ws: dict, db_session: Session) -> None:  # type: ignore[type-arg]
    first = client.put(viewport_url(ws), json={"x": -120.5, "y": 40, "zoom": 0.8}, headers=ada)
    assert first.status_code == 200
    assert (first.json()["x"], first.json()["y"], first.json()["zoom"]) == (-120.5, 40.0, 0.8)
    second = client.put(viewport_url(ws), json={"x": 0, "y": 0, "zoom": 1.5}, headers=ada).json()
    assert second["zoom"] == 1.5 and second["updated_at"] >= first.json()["updated_at"]
    assert client.get(viewport_url(ws), headers=ada).json() == second
    assert db_session.exec(select(func.count()).select_from(WorkspaceViewport)).one() == 1


def test_viewport_does_not_bump_workspace(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    client.put(viewport_url(ws), json={"x": 1, "y": 2, "zoom": 1}, headers=ada)
    assert get_ws(client, ada, ws)["updated_at"] == ws["updated_at"]


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"x": 0, "y": 0, "zoom": 0}, "zoom"),
        ({"x": 0, "y": 0, "zoom": -1}, "zoom"),
        ({"x": 0, "y": 0, "zoom": 11}, "zoom"),
        ({"x": 0, "y": 0}, "zoom"),
        ({"x": 1e12, "y": 0, "zoom": 1}, "x"),
        ({"x": 0, "y": 0, "zoom": 1, "user_id": str(uuid.uuid4())}, "user_id"),
    ],
)
def test_viewport_validation(client: TestClient, ada: dict[str, str], ws: dict, body: dict, field: str) -> None:  # type: ignore[type-arg]
    response = client.put(viewport_url(ws), json=body, headers=ada)
    assert response.status_code == 422
    assert [e["field"] for e in response.json()["errors"]] == [field]


def test_viewport_is_per_user(client: TestClient, ada: dict[str, str], grace: dict[str, str], ws: dict, db_session: Session) -> None:  # type: ignore[type-arg]
    # Workspaces cannot be shared yet, so give Grace a viewport row directly to
    # prove rows are keyed by user: Ada's view is unaffected by hers.
    client.put(viewport_url(ws), json={"x": 1, "y": 1, "zoom": 1}, headers=ada)
    grace_id = db_session.exec(select(User.id).where(User.email == "grace@example.com")).one()
    WorkspaceRepository(db_session).upsert_viewport(uuid.UUID(ws["id"]), grace_id, 999, 999, 2)
    assert client.get(viewport_url(ws), headers=ada).json()["x"] == 1.0
    assert db_session.exec(select(func.count()).select_from(WorkspaceViewport)).one() == 2


def test_viewport_on_another_users_workspace(client: TestClient, grace: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    for response in (
        client.get(viewport_url(ws), headers=grace),
        client.put(viewport_url(ws), json={"x": 0, "y": 0, "zoom": 1}, headers=grace),
    ):
        assert (response.status_code, response.json()) == (404, {"message": "Workspace not found"})


def test_viewports_are_deleted_with_workspace_and_user(client: TestClient, ada: dict[str, str], ws: dict, db_session: Session) -> None:  # type: ignore[type-arg]
    client.put(viewport_url(ws), json={"x": 0, "y": 0, "zoom": 1}, headers=ada)
    other = new_workspace(client, ada, "Other")
    client.put(viewport_url(other), json={"x": 0, "y": 0, "zoom": 1}, headers=ada)
    client.delete(f"{WS}/{ws['id']}", headers=ada)
    assert db_session.exec(select(func.count()).select_from(WorkspaceViewport)).one() == 1
    db_session.delete(db_session.exec(select(User)).one())
    db_session.flush()
    assert db_session.exec(select(func.count()).select_from(WorkspaceViewport)).one() == 0


@pytest.mark.parametrize(
    ("method", "path"),
    [("patch", "/canvas/positions"), ("get", "/canvas/viewport"), ("put", "/canvas/viewport")],
)
def test_canvas_endpoints_require_auth(client: TestClient, method: str, path: str) -> None:
    assert client.request(method, f"{WS}/{uuid.uuid4()}{path}", json={}).status_code == 401
