"""Topics API: hierarchy, ordering, moves, subtree deletion, timestamps, isolation."""

import uuid
from collections import defaultdict

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.modules.topic.model import Topic

WS = "/api/v1/workspaces"
TOPICS = "/api/v1/topics"


# --- Fixtures and helpers ---------------------------------------------------------------------


@pytest.fixture
def ada(auth_headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return auth_headers("ada@example.com")


@pytest.fixture
def grace(auth_headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return auth_headers("grace@example.com")


def new_workspace(client: TestClient, headers: dict[str, str], name: str = "Rust") -> dict:  # type: ignore[type-arg]
    response = client.post(WS, json={"name": name, "icon": "🦀", "color": "amber"}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def ws(client: TestClient, ada: dict[str, str]) -> dict:  # type: ignore[type-arg]
    return new_workspace(client, ada)


def add(client: TestClient, headers: dict[str, str], ws: dict, **fields: object) -> dict:  # type: ignore[type-arg]
    response = client.post(f"{WS}/{ws['id']}/topics", json=fields, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def all_topics(client: TestClient, headers: dict[str, str], ws: dict) -> list[dict]:  # type: ignore[type-arg]
    response = client.get(f"{WS}/{ws['id']}/topics", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["items"]


def tree(client: TestClient, headers: dict[str, str], ws: dict) -> dict[str | None, list[str]]:  # type: ignore[type-arg]
    """{parent title (None for top level): [child titles in order]}, checking gap-free order."""
    topics = all_topics(client, headers, ws)
    by_id = {t["id"]: t for t in topics}
    groups: dict[str | None, list[dict]] = defaultdict(list)  # type: ignore[type-arg]
    for t in topics:
        groups[t["parent_id"]].append(t)
    result: dict[str | None, list[str]] = {}
    for parent_id, children in groups.items():
        children.sort(key=lambda t: t["sort_order"])
        assert [c["sort_order"] for c in children] == list(range(len(children))), "sort_order has gaps"
        result[by_id[parent_id]["title"] if parent_id else None] = [c["title"] for c in children]
    return result


def get_ws(client: TestClient, headers: dict[str, str], ws: dict) -> dict:  # type: ignore[type-arg]
    return client.get(f"{WS}/{ws['id']}", headers=headers).json()


def move(client: TestClient, headers: dict[str, str], topic: dict, parent: dict | None, index: int | None = None):  # type: ignore[no-untyped-def,type-arg]
    body: dict[str, object] = {"parent_id": parent["id"] if parent else None}
    if index is not None:
        body["index"] = index
    return client.patch(f"{TOPICS}/{topic['id']}/move", json=body, headers=headers)


def field_errors(response) -> list[str]:  # type: ignore[no-untyped-def]
    assert response.status_code == 422, response.text
    return [e["field"] for e in response.json()["errors"]]


# --- Root topic created with the workspace ------------------------------------------------------------


def test_workspace_creation_creates_root_topic(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    topics = all_topics(client, ada, ws)
    assert len(topics) == 1
    root = topics[0]
    assert root["id"] == ws["root_topic_id"]
    assert (root["title"], root["icon"], root["color"]) == ("Rust", "🦀", "amber")
    assert (root["parent_id"], root["sort_order"], root["position_x"], root["position_y"]) == (None, 0, 0.0, 0.0)
    assert root["created_at"] == root["updated_at"] == ws["created_at"]


def test_deleting_workspace_deletes_its_topics(client: TestClient, ada: dict[str, str], ws: dict, db_session: Session) -> None:  # type: ignore[type-arg]
    add(client, ada, ws, parent_id=ws["root_topic_id"], title="Child")
    assert client.delete(f"{WS}/{ws['id']}", headers=ada).status_code == 204
    assert db_session.exec(select(func.count()).select_from(Topic)).one() == 0


# --- Create -------------------------------------------------------------------------------------------------


def test_create_defaults(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    topic = add(client, ada, ws, parent_id=ws["root_topic_id"])
    assert (topic["title"], topic["description"], topic["icon"], topic["color"]) == ("", "", None, None)
    assert topic["is_collapsed"] is False
    assert topic["direction"] is None
    assert topic["workspace_id"] == ws["id"]
    assert topic["created_at"] == topic["updated_at"]


def test_create_appends_and_inserts_at_index(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    root = ws["root_topic_id"]
    add(client, ada, ws, parent_id=root, title="A")
    add(client, ada, ws, parent_id=root, title="C")
    add(client, ada, ws, parent_id=root, title="B", index=1)
    add(client, ada, ws, parent_id=root, title="First", index=0)
    add(client, ada, ws, parent_id=root, title="Last", index=99)
    assert tree(client, ada, ws)["Rust"] == ["First", "A", "B", "C", "Last"]


def test_create_top_level_topics(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    add(client, ada, ws, title="Independent")
    add(client, ada, ws, title="Before root", index=0)
    assert tree(client, ada, ws)[None] == ["Before root", "Rust", "Independent"]


def test_create_with_all_fields(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    topic = add(
        client, ada, ws, parent_id=ws["root_topic_id"], title="  Ownership ", description="Borrowing rules",
        icon="📌", color="rose", position_x=120.5, position_y=-40, is_collapsed=True,
    )
    assert topic["title"] == "Ownership"
    assert (topic["icon"], topic["color"], topic["position_x"], topic["position_y"]) == ("📌", "rose", 120.5, -40.0)
    assert topic["is_collapsed"] is True


def test_create_rejects_parent_from_another_workspace(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    other = new_workspace(client, ada, "Other")
    response = client.post(f"{WS}/{ws['id']}/topics", json={"parent_id": other["root_topic_id"]}, headers=ada)
    assert field_errors(response) == ["parent_id"]
    unknown = client.post(f"{WS}/{ws['id']}/topics", json={"parent_id": str(uuid.uuid4())}, headers=ada)
    assert field_errors(unknown) == ["parent_id"]


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        ({"title": "x" * 201}, "title"),
        ({"color": "pink"}, "color"),
        ({"direction": "diagonal"}, "direction"),
        ({"icon": ""}, "icon"),
        ({"index": -1}, "index"),
        ({"position_x": 1e12}, "position_x"),
        ({"sort_order": 3}, "sort_order"),
        ({"workspace_id": str(uuid.uuid4())}, "workspace_id"),
    ],
)
def test_create_validation(client: TestClient, ada: dict[str, str], ws: dict, payload: dict, field: str) -> None:  # type: ignore[type-arg]
    assert field_errors(client.post(f"{WS}/{ws['id']}/topics", json=payload, headers=ada)) == [field]


def test_create_bumps_workspace_updated_at(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    add(client, ada, ws, title="New")
    assert get_ws(client, ada, ws)["updated_at"] > ws["updated_at"]


# --- Read -------------------------------------------------------------------------------------------------------


def test_list_is_flat_with_parent_ids(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    child = add(client, ada, ws, parent_id=ws["root_topic_id"], title="Child")
    grandchild = add(client, ada, ws, parent_id=child["id"], title="Grandchild")
    response = client.get(f"{WS}/{ws['id']}/topics", headers=ada).json()
    assert response["total"] == 3
    parents = {t["title"]: t["parent_id"] for t in response["items"]}
    assert parents == {"Rust": None, "Child": ws["root_topic_id"], "Grandchild": child["id"]}
    assert grandchild["parent_id"] == child["id"]


def test_get_and_children(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    root = ws["root_topic_id"]
    a = add(client, ada, ws, parent_id=root, title="A")
    add(client, ada, ws, parent_id=root, title="B")
    add(client, ada, ws, parent_id=a["id"], title="A1")
    assert client.get(f"{TOPICS}/{a['id']}", headers=ada).json() == a
    children = client.get(f"{TOPICS}/{root}/children", headers=ada).json()
    assert ([c["title"] for c in children["items"]], children["total"]) == (["A", "B"], 2)
    assert client.get(f"{TOPICS}/{uuid.uuid4()}", headers=ada).json() == {"message": "Topic not found"}


# --- Update --------------------------------------------------------------------------------------------------------


def test_content_update_bumps_topic_and_workspace(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    topic = add(client, ada, ws, title="Old")
    ws_before = get_ws(client, ada, ws)["updated_at"]
    body = client.patch(f"{TOPICS}/{topic['id']}", json={"title": "New", "description": "d"}, headers=ada).json()
    assert (body["title"], body["description"]) == ("New", "d")
    assert body["updated_at"] > topic["updated_at"]
    assert get_ws(client, ada, ws)["updated_at"] > ws_before


def test_position_update_bumps_only_workspace(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    topic = add(client, ada, ws, title="T")
    ws_before = get_ws(client, ada, ws)["updated_at"]
    body = client.patch(f"{TOPICS}/{topic['id']}", json={"position_x": 10, "position_y": 20}, headers=ada).json()
    assert (body["position_x"], body["position_y"]) == (10.0, 20.0)
    assert body["updated_at"] == topic["updated_at"]
    assert get_ws(client, ada, ws)["updated_at"] > ws_before


def test_collapse_bumps_nothing(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    topic = add(client, ada, ws, title="T")
    ws_before = get_ws(client, ada, ws)["updated_at"]
    body = client.patch(f"{TOPICS}/{topic['id']}", json={"is_collapsed": True}, headers=ada).json()
    assert body["is_collapsed"] is True
    assert body["updated_at"] == topic["updated_at"]
    assert get_ws(client, ada, ws)["updated_at"] == ws_before


@pytest.mark.parametrize("direction", ["left", "right", "up", "down"])
def test_create_with_direction(client: TestClient, ada: dict[str, str], ws: dict, direction: str) -> None:  # type: ignore[type-arg]
    topic = add(client, ada, ws, parent_id=ws["root_topic_id"], direction=direction)
    assert topic["direction"] == direction
    assert client.get(f"{TOPICS}/{topic['id']}", headers=ada).json()["direction"] == direction


def test_existing_topics_have_no_direction(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    # The workspace's root topic, created without one.
    assert [t["direction"] for t in all_topics(client, ada, ws)] == [None]


def test_direction_can_be_set_and_cleared(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    topic = add(client, ada, ws, parent_id=ws["root_topic_id"])
    body = client.patch(f"{TOPICS}/{topic['id']}", json={"direction": "left"}, headers=ada).json()
    assert body["direction"] == "left"
    body = client.patch(f"{TOPICS}/{topic['id']}", json={"direction": None}, headers=ada).json()
    assert body["direction"] is None
    assert client.get(f"{TOPICS}/{topic['id']}", headers=ada).json()["direction"] is None


def test_direction_update_bumps_only_workspace(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    """Layout data, like a position: the topic's updated_at stays."""
    topic = add(client, ada, ws, parent_id=ws["root_topic_id"])
    ws_before = get_ws(client, ada, ws)["updated_at"]
    body = client.patch(f"{TOPICS}/{topic['id']}", json={"direction": "up"}, headers=ada).json()
    assert body["direction"] == "up"
    assert body["updated_at"] == topic["updated_at"]
    assert get_ws(client, ada, ws)["updated_at"] > ws_before


def test_icon_and_color_can_be_cleared(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    topic = add(client, ada, ws, icon="📌", color="rose")
    body = client.patch(f"{TOPICS}/{topic['id']}", json={"icon": None, "color": None}, headers=ada).json()
    assert (body["icon"], body["color"]) == (None, None)


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        ({"title": None}, "title"),
        ({"is_collapsed": None}, "is_collapsed"),
        ({"position_x": None}, "position_x"),
        ({"parent_id": None}, "parent_id"),
        ({"sort_order": 0}, "sort_order"),
        ({"color": "pink"}, "color"),
        ({"direction": "diagonal"}, "direction"),
        ({"direction": "LEFT"}, "direction"),
    ],
)
def test_update_validation(client: TestClient, ada: dict[str, str], ws: dict, payload: dict, field: str) -> None:  # type: ignore[type-arg]
    topic = add(client, ada, ws)
    assert field_errors(client.patch(f"{TOPICS}/{topic['id']}", json=payload, headers=ada)) == [field]


# --- Move ----------------------------------------------------------------------------------------------------------------


@pytest.fixture
def abc(client: TestClient, ada: dict[str, str], ws: dict) -> dict[str, dict]:  # type: ignore[type-arg]
    """Rust -> [A, B, C]; A -> [A1, A2]."""
    root = ws["root_topic_id"]
    topics = {name: add(client, ada, ws, parent_id=root, title=name) for name in ("A", "B", "C")}
    for name in ("A1", "A2"):
        topics[name] = add(client, ada, ws, parent_id=topics["A"]["id"], title=name)
    topics["Rust"] = {"id": root}
    return topics


def test_reorder_within_parent(client: TestClient, ada: dict[str, str], ws: dict, abc: dict) -> None:  # type: ignore[type-arg]
    assert move(client, ada, abc["C"], abc["Rust"], index=0).status_code == 200
    assert tree(client, ada, ws)["Rust"] == ["C", "A", "B"]
    move(client, ada, abc["C"], abc["Rust"], index=2)
    assert tree(client, ada, ws)["Rust"] == ["A", "B", "C"]
    move(client, ada, abc["A"], abc["Rust"])  # no index: append
    assert tree(client, ada, ws)["Rust"] == ["B", "C", "A"]


def test_move_to_another_parent(client: TestClient, ada: dict[str, str], ws: dict, abc: dict) -> None:  # type: ignore[type-arg]
    body = move(client, ada, abc["B"], abc["A"], index=1).json()
    assert body["parent_id"] == abc["A"]["id"]
    result = tree(client, ada, ws)
    assert result["Rust"] == ["A", "C"]
    assert result["A"] == ["A1", "B", "A2"]


def test_move_to_top_level(client: TestClient, ada: dict[str, str], ws: dict, abc: dict) -> None:  # type: ignore[type-arg]
    assert move(client, ada, abc["A1"], None).json()["parent_id"] is None
    result = tree(client, ada, ws)
    assert result[None] == ["Rust", "A1"]
    assert result["A"] == ["A2"]


def test_move_carries_the_subtree(client: TestClient, ada: dict[str, str], ws: dict, abc: dict) -> None:  # type: ignore[type-arg]
    move(client, ada, abc["A"], abc["C"])
    result = tree(client, ada, ws)
    assert result["C"] == ["A"]
    assert result["A"] == ["A1", "A2"]


def test_move_rejects_self_and_descendants(client: TestClient, ada: dict[str, str], ws: dict, abc: dict) -> None:  # type: ignore[type-arg]
    for target in ("A", "A1"):
        response = move(client, ada, abc["A"], abc[target])
        assert field_errors(response) == ["parent_id"]
    deep = add(client, ada, ws, parent_id=abc["A1"]["id"], title="A1x")
    assert field_errors(move(client, ada, abc["Rust"], deep)) == ["parent_id"]
    assert tree(client, ada, ws)["Rust"] == ["A", "B", "C"]  # unchanged


def test_move_rejects_parent_in_other_workspace(client: TestClient, ada: dict[str, str], ws: dict, abc: dict) -> None:  # type: ignore[type-arg]
    other = new_workspace(client, ada, "Other")
    assert field_errors(move(client, ada, abc["B"], {"id": other["root_topic_id"]})) == ["parent_id"]
    assert field_errors(move(client, ada, abc["B"], {"id": str(uuid.uuid4())})) == ["parent_id"]


def test_move_requires_parent_id_key(client: TestClient, ada: dict[str, str], abc: dict) -> None:  # type: ignore[type-arg]
    response = client.patch(f"{TOPICS}/{abc['B']['id']}/move", json={"index": 0}, headers=ada)
    assert field_errors(response) == ["parent_id"]


def test_move_keeps_direction(client: TestClient, ada: dict[str, str], abc: dict) -> None:  # type: ignore[type-arg]
    client.patch(f"{TOPICS}/{abc['B']['id']}", json={"direction": "down"}, headers=ada)
    moved = move(client, ada, abc["B"], abc["A"]).json()
    assert moved["parent_id"] == abc["A"]["id"]
    assert moved["direction"] == "down"


def test_move_timestamps(client: TestClient, ada: dict[str, str], ws: dict, abc: dict) -> None:  # type: ignore[type-arg]
    b = client.get(f"{TOPICS}/{abc['B']['id']}", headers=ada).json()
    same_place = move(client, ada, abc["B"], abc["Rust"], index=1).json()
    assert same_place["updated_at"] == b["updated_at"]
    moved = move(client, ada, abc["B"], abc["Rust"], index=0).json()
    assert moved["updated_at"] > b["updated_at"]
    assert get_ws(client, ada, ws)["updated_at"] == moved["updated_at"]


# --- Delete -------------------------------------------------------------------------------------------------------------------


def test_delete_removes_subtree_and_closes_gap(
    client: TestClient, ada: dict[str, str], ws: dict, abc: dict, db_session: Session  # type: ignore[type-arg]
) -> None:
    assert client.delete(f"{TOPICS}/{abc['A']['id']}", headers=ada).status_code == 204
    result = tree(client, ada, ws)
    assert result["Rust"] == ["B", "C"]
    assert "A" not in result
    for name in ("A", "A1", "A2"):
        assert client.get(f"{TOPICS}/{abc[name]['id']}", headers=ada).status_code == 404
    assert db_session.exec(select(func.count()).select_from(Topic)).one() == 3


def test_delete_root_topic_leaves_workspace_empty(client: TestClient, ada: dict[str, str], ws: dict, abc: dict) -> None:  # type: ignore[type-arg]
    assert client.delete(f"{TOPICS}/{ws['root_topic_id']}", headers=ada).status_code == 204
    assert all_topics(client, ada, ws) == []
    assert get_ws(client, ada, ws)["updated_at"] > ws["updated_at"]


def test_delete_twice_is_404(client: TestClient, ada: dict[str, str], abc: dict) -> None:  # type: ignore[type-arg]
    client.delete(f"{TOPICS}/{abc['B']['id']}", headers=ada)
    assert client.delete(f"{TOPICS}/{abc['B']['id']}", headers=ada).status_code == 404


# --- Isolation -------------------------------------------------------------------------------------------------------------------


def test_other_user_cannot_reach_topics(
    client: TestClient, ada: dict[str, str], grace: dict[str, str], ws: dict, abc: dict  # type: ignore[type-arg]
) -> None:
    topic_url = f"{TOPICS}/{abc['A']['id']}"
    for response in (
        client.get(topic_url, headers=grace),
        client.patch(topic_url, json={"title": "pwned"}, headers=grace),
        client.patch(f"{topic_url}/move", json={"parent_id": None}, headers=grace),
        client.get(f"{topic_url}/children", headers=grace),
        client.delete(topic_url, headers=grace),
    ):
        assert (response.status_code, response.json()) == (404, {"message": "Topic not found"})
    for response in (
        client.get(f"{WS}/{ws['id']}/topics", headers=grace),
        client.post(f"{WS}/{ws['id']}/topics", json={"title": "x"}, headers=grace),
    ):
        assert (response.status_code, response.json()) == (404, {"message": "Workspace not found"})
    # Grace cannot hang her own topic under Ada's either.
    graces = new_workspace(client, grace, "Grace's")
    assert field_errors(move(client, grace, {"id": graces["root_topic_id"]}, abc["A"])) == ["parent_id"]
    assert tree(client, ada, ws)["A"] == ["A1", "A2"]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/api/v1/workspaces/{id}/topics"),
        ("get", "/api/v1/workspaces/{id}/topics"),
        ("get", "/api/v1/topics/{id}"),
        ("patch", "/api/v1/topics/{id}"),
        ("delete", "/api/v1/topics/{id}"),
        ("get", "/api/v1/topics/{id}/children"),
        ("patch", "/api/v1/topics/{id}/move"),
    ],
)
def test_all_endpoints_require_auth(client: TestClient, method: str, path: str) -> None:
    assert client.request(method, path.format(id=uuid.uuid4()), json={}).status_code == 401


# --- Database-level guarantees (bypassing the API) ----------------------------------------------------------------------------------


def _insert(db_session: Session, **values: object) -> None:
    """Raw INSERT into topics; `values` supplies workspace_id, parent_id and optionally id."""
    values.setdefault("id", uuid.uuid4())
    columns = ", ".join(values)
    params = ", ".join(f":{k}" for k in values)
    with db_session.begin_nested():
        db_session.execute(
            text(
                "INSERT INTO topics (title, description, sort_order, position_x, position_y,"
                f" created_at, updated_at, {columns}) VALUES ('', '', 0, 0, 0, now(), now(), {params})"
            ),
            values,
        )


def test_db_rejects_parent_in_other_workspace(client: TestClient, ada: dict[str, str], ws: dict, db_session: Session) -> None:  # type: ignore[type-arg]
    other = new_workspace(client, ada, "Other")
    with pytest.raises(IntegrityError, match="fk_topics_parent_id_topics"):
        _insert(db_session, workspace_id=ws["id"], parent_id=other["root_topic_id"])


def test_db_rejects_own_parent(ws: dict, db_session: Session) -> None:  # type: ignore[type-arg]
    topic_id = uuid.uuid4()
    with pytest.raises(IntegrityError, match="ck_topics_not_own_parent"):
        _insert(db_session, id=topic_id, workspace_id=ws["id"], parent_id=topic_id)


def test_db_rejects_unknown_direction(ws: dict, db_session: Session) -> None:  # type: ignore[type-arg]
    _insert(db_session, workspace_id=ws["id"], parent_id=None, direction="left")
    with pytest.raises(IntegrityError, match="ck_topics_direction"):
        _insert(db_session, workspace_id=ws["id"], parent_id=None, direction="diagonal")
