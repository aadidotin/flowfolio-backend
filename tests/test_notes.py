"""Notes API: TipTap JSON content, plain-text extraction, timestamps, cascades, isolation."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func
from sqlmodel import Session, select

from app.modules.note.content import MAX_DEPTH, extract_text, validate_document
from app.modules.note.model import Note

WS = "/api/v1/workspaces"
TOPICS = "/api/v1/topics"
NOTES = "/api/v1/notes"


def doc(*paragraphs: str) -> dict:  # type: ignore[type-arg]
    return {
        "type": "doc",
        "content": [{"type": "paragraph", "content": [{"type": "text", "text": p}]} for p in paragraphs],
    }


RICH = {
    "type": "doc",
    "content": [
        {"type": "heading", "attrs": {"level": 2}, "content": [{"type": "text", "text": "Ownership"}]},
        {"type": "paragraph", "content": [
            {"type": "text", "text": "Each value has "},
            {"type": "text", "marks": [{"type": "bold"}], "text": "one owner"},
            {"type": "hardBreak"},
            {"type": "text", "text": "and   many   borrowers"},
        ]},
        {"type": "taskList", "content": [
            {"type": "taskItem", "attrs": {"checked": True}, "content": [
                {"type": "paragraph", "content": [{"type": "text", "text": "read chapter 4"}]}
            ]},
        ]},
    ],
}


@pytest.fixture
def ada(auth_headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return auth_headers("ada@example.com")


@pytest.fixture
def grace(auth_headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return auth_headers("grace@example.com")


@pytest.fixture
def ws(client: TestClient, ada: dict[str, str]) -> dict:  # type: ignore[type-arg]
    return client.post(WS, json={"name": "Rust"}, headers=ada).json()


@pytest.fixture
def topic(client: TestClient, ada: dict[str, str], ws: dict) -> dict:  # type: ignore[type-arg]
    return client.post(f"{WS}/{ws['id']}/topics", json={"title": "Borrowing", "parent_id": ws["root_topic_id"]}, headers=ada).json()


def add_note(client: TestClient, headers: dict[str, str], topic: dict, **fields: object) -> dict:  # type: ignore[type-arg]
    response = client.post(f"{TOPICS}/{topic['id']}/notes", json=fields, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def field_errors(response) -> list[str]:  # type: ignore[no-untyped-def]
    assert response.status_code == 422, response.text
    return [e["field"] for e in response.json()["errors"]]


# --- Content helpers (unit) --------------------------------------------------------------------------


def test_extract_text_one_line_per_block() -> None:
    assert extract_text(RICH) == "Ownership\nEach value has one owner\nand many borrowers\nread chapter 4"
    assert extract_text({"type": "doc", "content": []}) == ""


@pytest.mark.parametrize(
    "bad",
    [
        {"type": "paragraph"},
        [],
        "text",
        {"type": "doc", "content": "nope"},
        {"type": "doc", "content": [{"text": "no type"}]},
        {"type": "doc", "content": [{"type": "text", "text": 5}]},
        {"type": "doc", "content": [None]},
    ],
)
def test_validate_rejects_malformed_documents(bad: object) -> None:
    with pytest.raises(ValueError):
        validate_document(bad)


def test_validate_limits_depth() -> None:
    root: dict = {"type": "doc"}  # type: ignore[type-arg]
    node = root
    for _ in range(MAX_DEPTH + 5):
        child: dict = {"type": "blockquote"}  # type: ignore[type-arg]
        node["content"] = [child]
        node = child
    with pytest.raises(ValueError, match="nested"):
        validate_document(root)


# --- Create / read --------------------------------------------------------------------------------------


def test_create_defaults_to_empty_document(client: TestClient, ada: dict[str, str], topic: dict) -> None:  # type: ignore[type-arg]
    note = add_note(client, ada, topic)
    assert (note["title"], note["content"], note["content_text"]) == ("", {"type": "doc", "content": []}, "")
    assert note["content_format"] == "tiptap"
    assert note["topic_id"] == topic["id"]
    assert note["created_at"] == note["updated_at"]


def test_default_documents_are_not_shared(client: TestClient, ada: dict[str, str], topic: dict) -> None:  # type: ignore[type-arg]
    first = add_note(client, ada, topic)
    client.patch(f"{NOTES}/{first['id']}", json={"content": doc("changed")}, headers=ada)
    assert add_note(client, ada, topic)["content"] == {"type": "doc", "content": []}


def test_create_stores_json_and_derives_text(client: TestClient, ada: dict[str, str], topic: dict) -> None:  # type: ignore[type-arg]
    note = add_note(client, ada, topic, title="  Rules ", content=RICH)
    assert note["title"] == "Rules"
    assert note["content"] == RICH
    assert note["content_text"] == "Ownership\nEach value has one owner\nand many borrowers\nread chapter 4"
    assert client.get(f"{NOTES}/{note['id']}", headers=ada).json() == note


def test_list_is_oldest_first(client: TestClient, ada: dict[str, str], topic: dict) -> None:  # type: ignore[type-arg]
    titles = ["first", "second", "third"]
    for title in titles:
        add_note(client, ada, topic, title=title)
    body = client.get(f"{TOPICS}/{topic['id']}/notes", headers=ada).json()
    assert ([n["title"] for n in body["items"]], body["total"]) == (titles, 3)


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        ({"content": {"type": "paragraph"}}, "content"),
        ({"content": "<p>html</p>"}, "content"),
        ({"content": {"type": "doc", "content": [{"text": "x"}]}}, "content"),
        ({"title": "x" * 201}, "title"),
        ({"content_text": "sneaky"}, "content_text"),
        ({"topic_id": str(uuid.uuid4())}, "topic_id"),
    ],
)
def test_create_validation(client: TestClient, ada: dict[str, str], topic: dict, payload: dict, field: str) -> None:  # type: ignore[type-arg]
    assert field_errors(client.post(f"{TOPICS}/{topic['id']}/notes", json=payload, headers=ada)) == [field]


def test_content_size_limit(client: TestClient, ada: dict[str, str], topic: dict) -> None:  # type: ignore[type-arg]
    huge = doc("x" * 1_000_001)
    assert field_errors(client.post(f"{TOPICS}/{topic['id']}/notes", json={"content": huge}, headers=ada)) == ["content"]


# --- Update / delete and timestamps ---------------------------------------------------------------------------


def test_update_content_rederives_text_and_bumps_topic_and_workspace(
    client: TestClient, ada: dict[str, str], ws: dict, topic: dict  # type: ignore[type-arg]
) -> None:
    note = add_note(client, ada, topic, content=doc("old"))
    body = client.patch(f"{NOTES}/{note['id']}", json={"content": doc("new", "text")}, headers=ada).json()
    assert body["content_text"] == "new\ntext"
    assert body["updated_at"] > note["updated_at"]
    topic_after = client.get(f"{TOPICS}/{topic['id']}", headers=ada).json()
    ws_after = client.get(f"{WS}/{ws['id']}", headers=ada).json()
    assert topic_after["updated_at"] == ws_after["updated_at"] == body["updated_at"]


def test_create_and_delete_bump_topic(client: TestClient, ada: dict[str, str], topic: dict) -> None:  # type: ignore[type-arg]
    note = add_note(client, ada, topic)
    after_create = client.get(f"{TOPICS}/{topic['id']}", headers=ada).json()["updated_at"]
    assert after_create == note["created_at"] > topic["updated_at"]
    assert client.delete(f"{NOTES}/{note['id']}", headers=ada).status_code == 204
    assert client.get(f"{TOPICS}/{topic['id']}", headers=ada).json()["updated_at"] > after_create
    assert client.get(f"{NOTES}/{note['id']}", headers=ada).status_code == 404


def test_noop_update_changes_nothing(client: TestClient, ada: dict[str, str], topic: dict) -> None:  # type: ignore[type-arg]
    note = add_note(client, ada, topic, title="T", content=doc("same"))
    assert client.patch(f"{NOTES}/{note['id']}", json={"title": "T", "content": doc("same")}, headers=ada).json() == note


@pytest.mark.parametrize(("payload", "field"), [({"title": None}, "title"), ({"content": None}, "content"), ({"content": []}, "content")])
def test_update_validation(client: TestClient, ada: dict[str, str], topic: dict, payload: dict, field: str) -> None:  # type: ignore[type-arg]
    note = add_note(client, ada, topic)
    assert field_errors(client.patch(f"{NOTES}/{note['id']}", json=payload, headers=ada)) == [field]


def test_notes_are_deleted_with_their_subtree(
    client: TestClient, ada: dict[str, str], ws: dict, topic: dict, db_session: Session  # type: ignore[type-arg]
) -> None:
    child = client.post(f"{WS}/{ws['id']}/topics", json={"parent_id": topic["id"]}, headers=ada).json()
    add_note(client, ada, topic)
    add_note(client, ada, child)
    keep = add_note(client, ada, {"id": ws["root_topic_id"]})
    client.delete(f"{TOPICS}/{topic['id']}", headers=ada)
    assert db_session.exec(select(Note.id)).all() == [uuid.UUID(keep["id"])]
    client.delete(f"{WS}/{ws['id']}", headers=ada)
    assert db_session.exec(select(func.count()).select_from(Note)).one() == 0


# --- Isolation -------------------------------------------------------------------------------------------------------------


def test_other_user_cannot_reach_notes(client: TestClient, ada: dict[str, str], grace: dict[str, str], topic: dict) -> None:  # type: ignore[type-arg]
    note = add_note(client, ada, topic, title="private")
    url = f"{NOTES}/{note['id']}"
    for response in (
        client.get(url, headers=grace),
        client.patch(url, json={"title": "pwned"}, headers=grace),
        client.delete(url, headers=grace),
    ):
        assert (response.status_code, response.json()) == (404, {"message": "Note not found"})
    for response in (
        client.get(f"{TOPICS}/{topic['id']}/notes", headers=grace),
        client.post(f"{TOPICS}/{topic['id']}/notes", json={}, headers=grace),
    ):
        assert (response.status_code, response.json()) == (404, {"message": "Topic not found"})
    assert client.get(url, headers=ada).json() == note


@pytest.mark.parametrize(
    ("method", "path"),
    [("post", "/api/v1/topics/{id}/notes"), ("get", "/api/v1/topics/{id}/notes"), ("get", "/api/v1/notes/{id}"),
     ("patch", "/api/v1/notes/{id}"), ("delete", "/api/v1/notes/{id}")],
)
def test_all_endpoints_require_auth(client: TestClient, method: str, path: str) -> None:
    assert client.request(method, path.format(id=uuid.uuid4()), json={}).status_code == 401
