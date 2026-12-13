"""Derived read fields for the web-UI: workspace topic_count and card previews,
topic note/attachment counts, and GET /tags across workspaces."""

from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event

WS = "/api/v1/workspaces"
TOPICS = "/api/v1/topics"


@pytest.fixture
def ada(auth_headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return auth_headers("ada@example.com")


@pytest.fixture
def grace(auth_headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return auth_headers("grace@example.com")


@contextmanager
def count_queries(engine: Engine) -> Iterator[list[str]]:
    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):  # type: ignore[no-untyped-def]
        # Only reads: the test harness adds SAVEPOINT statements of its own.
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


def add_topic(client: TestClient, headers: dict[str, str], ws: dict, **fields: object) -> dict:  # type: ignore[type-arg]
    response = client.post(f"{WS}/{ws['id']}/topics", json=fields, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


# --- Workspace topic_count -----------------------------------------------------------------------------


def test_topic_count_everywhere_a_workspace_is_returned(client: TestClient, ada: dict[str, str]) -> None:
    ws = client.post(WS, json={"name": "Rust"}, headers=ada).json()
    assert ws["topic_count"] == 1
    templated = client.post(WS, json={"name": "P", "template_id": "programming"}, headers=ada).json()
    assert templated["topic_count"] == 17

    add_topic(client, ada, ws, title="Ownership", parent_id=ws["root_topic_id"])
    assert client.get(f"{WS}/{ws['id']}", headers=ada).json()["topic_count"] == 2
    assert client.patch(f"{WS}/{ws['id']}", json={"name": "Rust 2"}, headers=ada).json()["topic_count"] == 2
    assert client.patch(f"{WS}/{ws['id']}", json={"name": "Rust 2"}, headers=ada).json()["topic_count"] == 2  # no-op
    assert client.post(f"{WS}/{ws['id']}/open", headers=ada).json()["topic_count"] == 2
    assert client.post(f"{WS}/{ws['id']}/duplicate", headers=ada).json()["topic_count"] == 2

    counts = {w["name"]: w["topic_count"] for w in client.get(WS, headers=ada).json()["items"]}
    assert counts == {"Rust 2": 2, "Rust 2 (copy)": 2, "P": 17}

    client.delete(f"{TOPICS}/{ws['root_topic_id']}", headers=ada)  # the whole subtree
    assert client.get(f"{WS}/{ws['id']}", headers=ada).json()["topic_count"] == 0

    hits = client.get("/api/v1/search", params={"q": "rust"}, headers=ada).json()
    assert {h["workspace"]["name"]: h["workspace"]["topic_count"] for h in hits["workspaces"]} == {
        "Rust 2": 0,
        "Rust 2 (copy)": 2,
    }
    topic_hit = client.get("/api/v1/search", params={"q": "backend"}, headers=ada).json()["topics"][0]
    assert topic_hit["workspace"]["topic_count"] == 17


# --- Card previews ------------------------------------------------------------------------------------------


def test_list_preview(client: TestClient, ada: dict[str, str], grace: dict[str, str]) -> None:
    ws = client.post(WS, json={"name": "Rust"}, headers=ada).json()
    child = add_topic(client, ada, ws, title="Child", parent_id=ws["root_topic_id"], position_x=300, position_y=40)
    client.post(WS, json={"name": "Theirs"}, headers=grace)

    plain = client.get(WS, headers=ada).json()["items"][0]
    assert plain["preview"] is None  # only on request

    item = client.get(WS, params={"preview": True}, headers=ada).json()["items"][0]
    assert item["preview"] == [
        {"id": ws["root_topic_id"], "parent_id": None, "x": 0.0, "y": 0.0},
        {"id": child["id"], "parent_id": ws["root_topic_id"], "x": 300.0, "y": 40.0},
    ]


def test_preview_is_capped_top_level_first_then_left_to_right(
    client: TestClient, ada: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = client.post(WS, json={"name": "Big"}, headers=ada).json()
    root = ws["root_topic_id"]
    far = add_topic(client, ada, ws, title="far", parent_id=root, position_x=900)
    near = add_topic(client, ada, ws, title="near", parent_id=root, position_x=300)
    loose = add_topic(client, ada, ws, title="loose", position_x=2000)  # top-level
    monkeypatch.setattr("app.modules.workspace.v1.service.MAX_PREVIEW_TOPICS", 3)
    preview = client.get(WS, params={"preview": True}, headers=ada).json()["items"][0]["preview"]
    assert [p["id"] for p in preview] == [root, loose["id"], near["id"]]
    assert far["id"] not in [p["id"] for p in preview]


def test_preview_of_an_empty_workspace_is_an_empty_list(client: TestClient, ada: dict[str, str]) -> None:
    ws = client.post(WS, json={"name": "Empty"}, headers=ada).json()
    client.delete(f"{TOPICS}/{ws['root_topic_id']}", headers=ada)
    item = client.get(WS, params={"preview": True}, headers=ada).json()["items"][0]
    assert (item["topic_count"], item["preview"]) == (0, [])


def test_workspace_list_query_count_does_not_grow_with_workspaces(
    client: TestClient, ada: dict[str, str], engine: Engine
) -> None:
    def listing_queries() -> int:
        with count_queries(engine) as statements:
            assert client.get(WS, params={"preview": True}, headers=ada).status_code == 200
        return len(statements)

    client.post(WS, json={"name": "One"}, headers=ada)
    few = listing_queries()
    for i in range(5):
        client.post(WS, json={"name": f"More {i}", "template_id": "pkm"}, headers=ada)
    assert listing_queries() == few


# --- Topic note/attachment counts -------------------------------------------------------------------------------


def test_topic_counts(client: TestClient, ada: dict[str, str]) -> None:
    ws = client.post(WS, json={"name": "Rust"}, headers=ada).json()
    topic = add_topic(client, ada, ws, title="Ownership", parent_id=ws["root_topic_id"])
    assert (topic["note_count"], topic["attachment_count"]) == (0, 0)

    client.post(f"{TOPICS}/{topic['id']}/notes", json={"title": "a"}, headers=ada)
    client.post(f"{TOPICS}/{topic['id']}/notes", json={"title": "b"}, headers=ada)
    link = client.post(
        f"{TOPICS}/{topic['id']}/attachments", json={"kind": "link", "value": "https://example.com"}, headers=ada
    ).json()

    def counts(t: dict) -> tuple[int, int]:  # type: ignore[type-arg]
        return t["note_count"], t["attachment_count"]

    assert counts(client.get(f"{TOPICS}/{topic['id']}", headers=ada).json()) == (2, 1)
    listed = {t["id"]: t for t in client.get(f"{WS}/{ws['id']}/topics", headers=ada).json()["items"]}
    assert counts(listed[topic["id"]]) == (2, 1)
    assert counts(listed[ws["root_topic_id"]]) == (0, 0)
    assert counts(client.get(f"{TOPICS}/{ws['root_topic_id']}/children", headers=ada).json()["items"][0]) == (2, 1)
    assert counts(client.patch(f"{TOPICS}/{topic['id']}", json={"title": "Own"}, headers=ada).json()) == (2, 1)
    hit = client.get("/api/v1/search", params={"q": "own"}, headers=ada).json()["topics"][0]
    assert counts(hit["topic"]) == (2, 1)
    copy = client.post(f"{WS}/{ws['id']}/topics/copy", json={"source_topic_ids": [topic["id"]]}, headers=ada).json()
    assert counts(copy["topics"][0]) == (2, 1)

    client.delete(f"/api/v1/attachments/{link['id']}", headers=ada)
    assert counts(client.get(f"{TOPICS}/{topic['id']}", headers=ada).json()) == (2, 0)


def test_topic_list_query_count_does_not_grow_with_topics(
    client: TestClient, ada: dict[str, str], engine: Engine
) -> None:
    ws = client.post(WS, json={"name": "Rust"}, headers=ada).json()

    def listing_queries() -> int:
        with count_queries(engine) as statements:
            assert client.get(f"{WS}/{ws['id']}/topics", headers=ada).status_code == 200
        return len(statements)

    few = listing_queries()
    for i in range(10):
        topic = add_topic(client, ada, ws, title=f"t{i}")
        client.post(f"{TOPICS}/{topic['id']}/notes", json={"title": "n"}, headers=ada)
    assert listing_queries() == few


# --- GET /tags -----------------------------------------------------------------------------------------------------------


def test_list_tags_across_active_workspaces(client: TestClient, ada: dict[str, str], grace: dict[str, str]) -> None:
    one = client.post(WS, json={"name": "One"}, headers=ada).json()
    two = client.post(WS, json={"name": "Two"}, headers=ada).json()
    archived = client.post(WS, json={"name": "Old"}, headers=ada).json()
    theirs = client.post(WS, json={"name": "G"}, headers=grace).json()
    for ws, name in ((one, "rust"), (one, "Async"), (two, "Rust"), (archived, "legacy")):
        client.post(f"{WS}/{ws['id']}/tags", json={"name": name}, headers=ada)
    client.post(f"{WS}/{theirs['id']}/tags", json={"name": "secret"}, headers=grace)
    client.patch(f"{WS}/{archived['id']}", json={"is_archived": True}, headers=ada)

    body = client.get("/api/v1/tags", headers=ada).json()
    assert [(t["name"], t["workspace_id"]) for t in body["items"]] == sorted(
        [("Async", one["id"]), ("rust", one["id"]), ("Rust", two["id"])],
        key=lambda pair: (pair[0].lower(), pair[1]),
    )
    assert body["total"] == 3
    assert client.get("/api/v1/tags").status_code == 401
