"""Tags API: find-or-create, rename rules, topic tag order, filtering, cascades, isolation."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.modules.tag.model import Tag, TopicTag
from app.modules.tag.repository import TagRepository

WS = "/api/v1/workspaces"
TOPICS = "/api/v1/topics"
TAGS = "/api/v1/tags"


@pytest.fixture
def ada(auth_headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return auth_headers("ada@example.com")


@pytest.fixture
def grace(auth_headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return auth_headers("grace@example.com")


def new_workspace(client: TestClient, headers: dict[str, str], name: str = "Rust") -> dict:  # type: ignore[type-arg]
    return client.post(WS, json={"name": name}, headers=headers).json()


@pytest.fixture
def ws(client: TestClient, ada: dict[str, str]) -> dict:  # type: ignore[type-arg]
    return new_workspace(client, ada)


def new_topic(client: TestClient, headers: dict[str, str], ws: dict, title: str) -> dict:  # type: ignore[type-arg]
    return client.post(f"{WS}/{ws['id']}/topics", json={"title": title, "parent_id": ws["root_topic_id"]}, headers=headers).json()


def tag(client: TestClient, headers: dict[str, str], ws: dict, name: str, expected: int = 201, **fields: object) -> dict:  # type: ignore[type-arg]
    response = client.post(f"{WS}/{ws['id']}/tags", json={"name": name, **fields}, headers=headers)
    assert response.status_code == expected, response.text
    return response.json()


def topic_tag_names(client: TestClient, headers: dict[str, str], topic: dict) -> list[str]:  # type: ignore[type-arg]
    return [t["name"] for t in client.get(f"{TOPICS}/{topic['id']}/tags", headers=headers).json()["items"]]


def field_errors(response) -> list[str]:  # type: ignore[no-untyped-def]
    assert response.status_code == 422, response.text
    return [e["field"] for e in response.json()["errors"]]


def ws_updated(client: TestClient, headers: dict[str, str], ws: dict) -> str:  # type: ignore[type-arg]
    return client.get(f"{WS}/{ws['id']}", headers=headers).json()["updated_at"]


# --- Tags -----------------------------------------------------------------------------------------------------


def test_create_rotates_colors(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    colors = [tag(client, ada, ws, f"t{i}")["color"] for i in range(8)]
    assert colors == ["blue", "violet", "emerald", "amber", "rose", "cyan", "slate", "blue"]
    assert tag(client, ada, ws, "chosen", color="rose")["color"] == "rose"


def test_create_is_find_or_create_ignoring_case_and_spacing(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    first = tag(client, ada, ws, "  Async   Rust ")
    assert first["name"] == "Async Rust"
    again = tag(client, ada, ws, "async rust", expected=200, color="rose")
    assert again == first  # same tag, unchanged (the color in the request is ignored)
    assert client.get(f"{WS}/{ws['id']}/tags", headers=ada).json()["total"] == 1


def test_same_name_in_another_workspace_is_another_tag(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    other = new_workspace(client, ada, "Other")
    assert tag(client, ada, ws, "shared")["id"] != tag(client, ada, other, "shared")["id"]


@pytest.mark.parametrize(
    ("payload", "field"),
    [({"name": "   "}, "name"), ({"name": "x" * 33}, "name"), ({}, "name"), ({"name": "ok", "color": "pink"}, "color"),
     ({"name": "ok", "workspace_id": str(uuid.uuid4())}, "workspace_id")],
)
def test_create_validation(client: TestClient, ada: dict[str, str], ws: dict, payload: dict, field: str) -> None:  # type: ignore[type-arg]
    assert field_errors(client.post(f"{WS}/{ws['id']}/tags", json=payload, headers=ada)) == [field]


def test_list_is_sorted_by_name_ignoring_case(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    for name in ("beta", "Alpha", "gamma"):
        tag(client, ada, ws, name)
    body = client.get(f"{WS}/{ws['id']}/tags", headers=ada).json()
    assert ([t["name"] for t in body["items"]], body["total"]) == (["Alpha", "beta", "gamma"], 3)


def test_rename_and_recolor(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    t = tag(client, ada, ws, "rust")
    body = client.patch(f"{TAGS}/{t['id']}", json={"name": "Rust", "color": "amber"}, headers=ada).json()
    assert (body["name"], body["color"]) == ("Rust", "amber")  # case-only rename of itself is fine
    assert body["updated_at"] > t["updated_at"]
    assert client.get(f"{TAGS}/{t['id']}", headers=ada).json() == body


def test_rename_onto_another_tags_name_is_409(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    taken = tag(client, ada, ws, "Rust")
    other = tag(client, ada, ws, "Go")
    response = client.patch(f"{TAGS}/{other['id']}", json={"name": " rust "}, headers=ada)
    assert response.status_code == 409
    assert response.json() == {
        "message": "A tag with this name already exists in the workspace",
        "data": {"existing_tag_id": taken["id"]},
    }


@pytest.mark.parametrize(("payload", "field"), [({"name": None}, "name"), ({"color": None}, "color"), ({"name": ""}, "name")])
def test_update_validation(client: TestClient, ada: dict[str, str], ws: dict, payload: dict, field: str) -> None:  # type: ignore[type-arg]
    t = tag(client, ada, ws, "x")
    assert field_errors(client.patch(f"{TAGS}/{t['id']}", json=payload, headers=ada)) == [field]


def test_tag_management_does_not_bump_workspace(client: TestClient, ada: dict[str, str], ws: dict) -> None:  # type: ignore[type-arg]
    before = ws_updated(client, ada, ws)
    t = tag(client, ada, ws, "x")
    client.patch(f"{TAGS}/{t['id']}", json={"name": "y"}, headers=ada)
    client.delete(f"{TAGS}/{t['id']}", headers=ada)
    assert ws_updated(client, ada, ws) == before


# --- A topic's tags ----------------------------------------------------------------------------------------------


@pytest.fixture
def setup(client: TestClient, ada: dict[str, str], ws: dict) -> dict:  # type: ignore[type-arg]
    topic = new_topic(client, ada, ws, "Borrowing")
    tags = {name: tag(client, ada, ws, name) for name in ("zeta", "alpha", "mid")}
    return {"topic": topic, "tags": tags}


def test_add_keeps_added_order_and_is_idempotent(client: TestClient, ada: dict[str, str], ws: dict, setup: dict) -> None:  # type: ignore[type-arg]
    topic, tags = setup["topic"], setup["tags"]
    for name in ("zeta", "alpha", "mid"):
        response = client.post(f"{TOPICS}/{topic['id']}/tags/{tags[name]['id']}", headers=ada)
        assert response.status_code == 200
    assert topic_tag_names(client, ada, topic) == ["zeta", "alpha", "mid"]  # not alphabetical
    stamp = client.get(f"{TOPICS}/{topic['id']}", headers=ada).json()["updated_at"]
    again = client.post(f"{TOPICS}/{topic['id']}/tags/{tags['zeta']['id']}", headers=ada).json()
    assert [t["name"] for t in again["items"]] == ["zeta", "alpha", "mid"]
    assert client.get(f"{TOPICS}/{topic['id']}", headers=ada).json()["updated_at"] == stamp


def test_topic_read_includes_tag_ids_in_order(client: TestClient, ada: dict[str, str], ws: dict, setup: dict) -> None:  # type: ignore[type-arg]
    topic, tags = setup["topic"], setup["tags"]
    client.post(f"{TOPICS}/{topic['id']}/tags/{tags['mid']['id']}", headers=ada)
    client.post(f"{TOPICS}/{topic['id']}/tags/{tags['alpha']['id']}", headers=ada)
    expected = [tags["mid"]["id"], tags["alpha"]["id"]]
    assert client.get(f"{TOPICS}/{topic['id']}", headers=ada).json()["tag_ids"] == expected
    listed = {t["id"]: t["tag_ids"] for t in client.get(f"{WS}/{ws['id']}/topics", headers=ada).json()["items"]}
    assert listed == {topic["id"]: expected, ws["root_topic_id"]: []}


def test_tagging_bumps_topic_and_workspace(client: TestClient, ada: dict[str, str], ws: dict, setup: dict) -> None:  # type: ignore[type-arg]
    topic, tags = setup["topic"], setup["tags"]
    client.post(f"{TOPICS}/{topic['id']}/tags/{tags['mid']['id']}", headers=ada)
    after = client.get(f"{TOPICS}/{topic['id']}", headers=ada).json()["updated_at"]
    assert after > topic["updated_at"]
    assert ws_updated(client, ada, ws) == after


def test_remove_and_remove_again(client: TestClient, ada: dict[str, str], setup: dict) -> None:  # type: ignore[type-arg]
    topic, tags = setup["topic"], setup["tags"]
    client.post(f"{TOPICS}/{topic['id']}/tags/{tags['mid']['id']}", headers=ada)
    for _ in range(2):
        assert client.delete(f"{TOPICS}/{topic['id']}/tags/{tags['mid']['id']}", headers=ada).status_code == 204
    assert topic_tag_names(client, ada, topic) == []


def test_replace_sets_exact_order(client: TestClient, ada: dict[str, str], setup: dict) -> None:  # type: ignore[type-arg]
    topic, tags = setup["topic"], setup["tags"]
    url = f"{TOPICS}/{topic['id']}/tags"
    body = client.put(url, json={"tag_ids": [tags["mid"]["id"], tags["zeta"]["id"]]}, headers=ada).json()
    assert [t["name"] for t in body["items"]] == ["mid", "zeta"]
    body = client.put(url, json={"tag_ids": [tags["zeta"]["id"], tags["alpha"]["id"], tags["mid"]["id"]]}, headers=ada).json()
    assert [t["name"] for t in body["items"]] == ["zeta", "alpha", "mid"]
    stamp = client.get(f"{TOPICS}/{topic['id']}", headers=ada).json()["updated_at"]
    client.put(url, json={"tag_ids": [tags["zeta"]["id"], tags["alpha"]["id"], tags["mid"]["id"]]}, headers=ada)
    assert client.get(f"{TOPICS}/{topic['id']}", headers=ada).json()["updated_at"] == stamp  # same list: no change
    assert client.put(url, json={"tag_ids": []}, headers=ada).json() == {"items": [], "total": 0}


def test_replace_is_all_or_nothing(client: TestClient, ada: dict[str, str], ws: dict, setup: dict) -> None:  # type: ignore[type-arg]
    topic, tags = setup["topic"], setup["tags"]
    url = f"{TOPICS}/{topic['id']}/tags"
    client.put(url, json={"tag_ids": [tags["alpha"]["id"]]}, headers=ada)
    foreign = tag(client, ada, new_workspace(client, ada, "Other"), "foreign")
    response = client.put(url, json={"tag_ids": [tags["mid"]["id"], foreign["id"], str(uuid.uuid4())]}, headers=ada)
    assert field_errors(response) == ["tag_ids.1", "tag_ids.2"]
    assert topic_tag_names(client, ada, topic) == ["alpha"]
    assert field_errors(client.put(url, json={"tag_ids": [tags["mid"]["id"]] * 2}, headers=ada)) == ["tag_ids"]


def test_add_tag_from_another_workspace_is_422(client: TestClient, ada: dict[str, str], setup: dict) -> None:  # type: ignore[type-arg]
    foreign = tag(client, ada, new_workspace(client, ada, "Other"), "foreign")
    response = client.post(f"{TOPICS}/{setup['topic']['id']}/tags/{foreign['id']}", headers=ada)
    assert field_errors(response) == ["tag_id"]


def test_filter_topics_by_tags(client: TestClient, ada: dict[str, str], ws: dict, setup: dict) -> None:  # type: ignore[type-arg]
    tags = setup["tags"]
    a, b = setup["topic"], new_topic(client, ada, ws, "Lifetimes")
    client.post(f"{TOPICS}/{a['id']}/tags/{tags['alpha']['id']}", headers=ada)
    client.post(f"{TOPICS}/{b['id']}/tags/{tags['mid']['id']}", headers=ada)

    def titles(*tag_ids: str) -> list[str]:
        params = [("tag_id", t) for t in tag_ids]
        return sorted(t["title"] for t in client.get(f"{WS}/{ws['id']}/topics", params=params, headers=ada).json()["items"])

    assert titles(tags["alpha"]["id"]) == ["Borrowing"]
    assert titles(tags["alpha"]["id"], tags["mid"]["id"]) == ["Borrowing", "Lifetimes"]  # any
    assert titles(tags["zeta"]["id"]) == []
    assert titles() == ["Borrowing", "Lifetimes", "Rust"]


def test_deleting_a_tag_removes_it_from_topics(client: TestClient, ada: dict[str, str], setup: dict, db_session: Session) -> None:  # type: ignore[type-arg]
    topic, tags = setup["topic"], setup["tags"]
    client.put(f"{TOPICS}/{topic['id']}/tags", json={"tag_ids": [tags["alpha"]["id"], tags["mid"]["id"]]}, headers=ada)
    assert client.delete(f"{TAGS}/{tags['alpha']['id']}", headers=ada).status_code == 204
    assert topic_tag_names(client, ada, topic) == ["mid"]
    assert client.get(f"{TAGS}/{tags['alpha']['id']}", headers=ada).status_code == 404


def test_cascades_from_topic_and_workspace(client: TestClient, ada: dict[str, str], ws: dict, setup: dict, db_session: Session) -> None:  # type: ignore[type-arg]
    topic, tags = setup["topic"], setup["tags"]
    client.post(f"{TOPICS}/{topic['id']}/tags/{tags['alpha']['id']}", headers=ada)
    client.delete(f"{TOPICS}/{topic['id']}", headers=ada)
    assert db_session.exec(select(func.count()).select_from(TopicTag)).one() == 0
    assert db_session.exec(select(func.count()).select_from(Tag)).one() == 3  # tags survive their topics
    client.delete(f"{WS}/{ws['id']}", headers=ada)
    assert db_session.exec(select(func.count()).select_from(Tag)).one() == 0


# --- Isolation ---------------------------------------------------------------------------------------------------------------


def test_other_user_cannot_reach_tags(client: TestClient, ada: dict[str, str], grace: dict[str, str], ws: dict, setup: dict) -> None:  # type: ignore[type-arg]
    topic, alpha = setup["topic"], setup["tags"]["alpha"]
    for response in (
        client.get(f"{TAGS}/{alpha['id']}", headers=grace),
        client.patch(f"{TAGS}/{alpha['id']}", json={"name": "pwned"}, headers=grace),
        client.delete(f"{TAGS}/{alpha['id']}", headers=grace),
    ):
        assert (response.status_code, response.json()) == (404, {"message": "Tag not found"})
    for response in (client.get(f"{WS}/{ws['id']}/tags", headers=grace), client.post(f"{WS}/{ws['id']}/tags", json={"name": "x"}, headers=grace)):
        assert (response.status_code, response.json()) == (404, {"message": "Workspace not found"})
    for response in (
        client.get(f"{TOPICS}/{topic['id']}/tags", headers=grace),
        client.put(f"{TOPICS}/{topic['id']}/tags", json={"tag_ids": []}, headers=grace),
        client.post(f"{TOPICS}/{topic['id']}/tags/{alpha['id']}", headers=grace),
        client.delete(f"{TOPICS}/{topic['id']}/tags/{alpha['id']}", headers=grace),
    ):
        assert (response.status_code, response.json()) == (404, {"message": "Topic not found"})
    # Grace cannot put Ada's tag on her own topic.
    graces = new_workspace(client, grace, "Grace's")
    response = client.post(f"{TOPICS}/{graces['root_topic_id']}/tags/{alpha['id']}", headers=grace)
    assert (response.status_code, response.json()) == (404, {"message": "Tag not found"})
    assert client.get(f"{TAGS}/{alpha['id']}", headers=ada).json() == alpha


@pytest.mark.parametrize(
    ("method", "path"),
    [("post", "/api/v1/workspaces/{id}/tags"), ("get", "/api/v1/workspaces/{id}/tags"), ("get", "/api/v1/tags/{id}"),
     ("patch", "/api/v1/tags/{id}"), ("delete", "/api/v1/tags/{id}"), ("get", "/api/v1/topics/{id}/tags"),
     ("put", "/api/v1/topics/{id}/tags"), ("post", "/api/v1/topics/{id}/tags/{id}"), ("delete", "/api/v1/topics/{id}/tags/{id}")],
)
def test_all_endpoints_require_auth(client: TestClient, method: str, path: str) -> None:
    assert client.request(method, path.format(id=uuid.uuid4()), json={}).status_code == 401


# --- Lost race and database guarantees ------------------------------------------------------------------------------------------


def test_create_race_returns_the_winner(client: TestClient, ada: dict[str, str], ws: dict, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[type-arg]
    winner = tag(client, ada, ws, "Rust")
    real = TagRepository.find_by_name
    calls = {"n": 0}

    def miss_first(self, workspace_id, name):  # type: ignore[no-untyped-def]
        calls["n"] += 1
        return None if calls["n"] == 1 else real(self, workspace_id, name)

    monkeypatch.setattr(TagRepository, "find_by_name", miss_first)
    assert tag(client, ada, ws, "RUST", expected=200)["id"] == winner["id"]


def _insert_tag(db_session: Session, workspace_id: str, name: str) -> uuid.UUID:
    tag_id = uuid.uuid4()
    with db_session.begin_nested():
        db_session.execute(
            text("INSERT INTO tags (id, workspace_id, name, color, created_at, updated_at) VALUES (:id, :ws, :name, 'blue', now(), now())"),
            {"id": tag_id, "ws": workspace_id, "name": name},
        )
    return tag_id


def test_db_rejects_case_insensitive_duplicate_name(ws: dict, db_session: Session) -> None:  # type: ignore[type-arg]
    _insert_tag(db_session, ws["id"], "Rust")
    with pytest.raises(IntegrityError, match="uq_tags_workspace_id_lower_name"):
        _insert_tag(db_session, ws["id"], "rUST")


def test_db_rejects_cross_workspace_topic_tag(client: TestClient, ada: dict[str, str], ws: dict, db_session: Session) -> None:  # type: ignore[type-arg]
    other = new_workspace(client, ada, "Other")
    foreign_tag = _insert_tag(db_session, other["id"], "foreign")
    with pytest.raises(IntegrityError, match="fk_topic_tags_tag_same_workspace"):
        with db_session.begin_nested():
            db_session.execute(
                text("INSERT INTO topic_tags (topic_id, tag_id, workspace_id, position, created_at) VALUES (:t, :g, :ws, 0, now())"),
                {"t": ws["root_topic_id"], "g": foreign_tag, "ws": ws["id"]},
            )
