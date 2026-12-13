"""Copying content: POST /workspaces/{id}/topics/copy (paste, duplicate topic)
and POST /workspaces/{id}/duplicate, including tags, uploaded files, ordering,
validation, isolation and cleanup on failure."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.core.storage import LocalStorage
from app.modules.tag.model import Tag
from app.modules.tag.repository import TagRepository

WS = "/api/v1/workspaces"
TOPICS = "/api/v1/topics"
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64
NOTE = {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "ownership rules"}]}]}


@pytest.fixture
def ada(auth_headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return auth_headers("ada@example.com")


@pytest.fixture
def grace(auth_headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return auth_headers("grace@example.com")


def field_errors(response) -> list[str]:  # type: ignore[no-untyped-def]
    assert response.status_code == 422, response.text
    return [e["field"] for e in response.json()["errors"]]


def stored_files(storage: LocalStorage) -> list[Path]:
    return sorted(p for p in storage.root.rglob("*") if p.is_file()) if storage.root.exists() else []


class Fixture:
    """Workspace A: R(X(Y), Z). X tagged [Rust, core], Y [core]; note and uploaded
    PNG on Y; link on X; relationships X-Y (inside the subtree) and X-Z (leaves it)."""

    def __init__(self, client: TestClient, headers: dict[str, str]) -> None:
        self.client, self.headers = client, headers
        self.ws = self.post(WS, {"name": "A"})
        self.root = self.ws["root_topic_id"]
        self.x = self.post(f"{WS}/{self.ws['id']}/topics", {"title": "X", "parent_id": self.root, "position_x": 300, "position_y": 0, "is_collapsed": True, "direction": "left"})
        self.y = self.post(f"{WS}/{self.ws['id']}/topics", {"title": "Y", "parent_id": self.x["id"], "position_x": 600, "position_y": 50, "direction": "up"})
        self.z = self.post(f"{WS}/{self.ws['id']}/topics", {"title": "Z", "parent_id": self.root, "position_x": 300, "position_y": 200})
        self.rust = self.post(f"{WS}/{self.ws['id']}/tags", {"name": "Rust", "color": "rose"}, status=201)
        self.core = self.post(f"{WS}/{self.ws['id']}/tags", {"name": "core", "color": "amber"}, status=201)
        self.unused = self.post(f"{WS}/{self.ws['id']}/tags", {"name": "unused"}, status=201)
        self.put(f"{TOPICS}/{self.x['id']}/tags", {"tag_ids": [self.rust["id"], self.core["id"]]})
        self.put(f"{TOPICS}/{self.y['id']}/tags", {"tag_ids": [self.core["id"]]})
        self.note = self.post(f"{TOPICS}/{self.y['id']}/notes", {"title": "Borrowing", "content": NOTE})
        self.note2 = self.post(f"{TOPICS}/{self.y['id']}/notes", {"title": "Second"})
        self.link = self.post(f"{TOPICS}/{self.x['id']}/attachments", {"kind": "link", "title": "Book", "value": "https://doc.rust-lang.org"})
        response = client.post(
            f"{TOPICS}/{self.y['id']}/attachments/upload", files={"file": ("diagram.png", PNG)}, data={"title": "Diagram"}, headers=headers
        )
        assert response.status_code == 201, response.text
        self.file = response.json()
        rel = f"{WS}/{self.ws['id']}/relationships"
        self.inner = self.post(rel, {"source_topic_id": self.x["id"], "target_topic_id": self.y["id"], "relationship_type": "uses", "label": "inner"})
        self.outer = self.post(rel, {"source_topic_id": self.x["id"], "target_topic_id": self.z["id"]})

    def post(self, url: str, body: dict, status: int = 201) -> dict:  # type: ignore[type-arg]
        response = self.client.post(url, json=body, headers=self.headers)
        assert response.status_code == status, response.text
        return response.json()

    def put(self, url: str, body: dict) -> dict:  # type: ignore[type-arg]
        response = self.client.put(url, json=body, headers=self.headers)
        assert response.status_code == 200, response.text
        return response.json()

    def copy(self, workspace_id: str, **body: object):  # type: ignore[no-untyped-def]
        return self.client.post(f"{WS}/{workspace_id}/topics/copy", json=body, headers=self.headers)

    def children(self, topic_id: str) -> list[dict]:  # type: ignore[type-arg]
        return self.client.get(f"{TOPICS}/{topic_id}/children", headers=self.headers).json()["items"]


@pytest.fixture
def a(client: TestClient, ada: dict[str, str]) -> Fixture:
    return Fixture(client, ada)


# --- Copy within a workspace (duplicate) -------------------------------------------------------------


def test_duplicate_topic_copies_subtree_and_everything_attached(
    client: TestClient, ada: dict[str, str], a: Fixture, storage: LocalStorage
) -> None:
    response = a.copy(
        a.ws["id"],
        source_topic_ids=[a.x["id"]],
        parent_id=a.root,
        index=a.x["sort_order"] + 1,
        position={"x": 300, "y": 400},
        title_suffix=" (copy)",
    )
    assert response.status_code == 201, response.text
    body = response.json()
    ids = body["id_map"]

    x_copy, y_copy = ids[a.x["id"]], ids[a.y["id"]]
    assert body["root_topic_ids"] == [x_copy]
    topics = {t["id"]: t for t in body["topics"]}
    assert set(topics) == {x_copy, y_copy}
    assert topics[x_copy]["title"] == "X (copy)" and topics[y_copy]["title"] == "Y"  # suffix on roots only
    assert topics[x_copy]["parent_id"] == a.root and topics[y_copy]["parent_id"] == x_copy
    assert (topics[x_copy]["position_x"], topics[x_copy]["position_y"]) == (300, 400)
    assert (topics[y_copy]["position_x"], topics[y_copy]["position_y"]) == (600, 450)  # same offset
    assert topics[x_copy]["is_collapsed"] is True
    assert (topics[x_copy]["direction"], topics[y_copy]["direction"]) == ("left", "up")
    # Same workspace: same tags, same order, nothing created.
    assert topics[x_copy]["tag_ids"] == [a.rust["id"], a.core["id"]]
    assert topics[y_copy]["tag_ids"] == [a.core["id"]]
    assert body["tags_created"] == []
    assert ids[a.rust["id"]] == a.rust["id"]

    # Placed right after X; Z moved down.
    assert [c["title"] for c in a.children(a.root)] == ["X", "X (copy)", "Z"]
    assert [c["sort_order"] for c in a.children(a.root)] == [0, 1, 2]

    # Only the relationship inside the copied subtree.
    assert [r["label"] for r in body["relationships"]] == ["inner"]
    assert ids[a.inner["id"]] == body["relationships"][0]["id"]
    assert a.outer["id"] not in ids

    # Notes in order, with content and search text.
    notes = client.get(f"{TOPICS}/{y_copy}/notes", headers=ada).json()["items"]
    assert [n["title"] for n in notes] == ["Borrowing", "Second"]
    assert notes[0]["content"] == NOTE and notes[0]["content_text"] == "ownership rules"
    assert [n["id"] for n in body["notes"]] == [ids[a.note["id"]], ids[a.note2["id"]]]

    # Attachments: the link, and the uploaded file with its own stored copy.
    assert len(stored_files(storage)) == 2
    file_copy = client.get(f"{TOPICS}/{y_copy}/attachments", headers=ada).json()["items"][0]
    assert file_copy["file"]["name"] == "diagram.png" and file_copy["title"] == "Diagram"
    assert client.get(file_copy["file"]["download_url"], headers=ada).content == PNG
    assert [x["value"] for x in client.get(f"{TOPICS}/{x_copy}/attachments", headers=ada).json()["items"]] == [
        "https://doc.rust-lang.org"
    ]
    assert body["skipped_attachment_ids"] == []

    # Deleting the original leaves the copy's file intact.
    assert client.delete(f"{TOPICS}/{a.x['id']}", headers=ada).status_code == 204
    assert len(stored_files(storage)) == 1
    assert client.get(f"/api/v1/attachments/{file_copy['id']}/download", headers=ada).content == PNG


def test_response_matches_what_is_stored(client: TestClient, ada: dict[str, str], a: Fixture) -> None:
    body = a.copy(a.ws["id"], source_topic_ids=[a.x["id"]], parent_id=a.root).json()
    stored = {t["id"]: t for t in client.get(f"{WS}/{a.ws['id']}/topics", headers=ada).json()["items"]}
    for topic in body["topics"]:
        assert stored[topic["id"]] == topic
    assert body["topics"][0]["sort_order"] == 2  # appended after X and Z by default


def test_selected_descendants_come_along_once_and_order_is_kept(a: Fixture) -> None:
    body = a.copy(a.ws["id"], source_topic_ids=[a.z["id"], a.y["id"], a.x["id"]], parent_id=None, index=0).json()
    ids = body["id_map"]
    # Y is under X, so only Z and X are roots, in the order given.
    assert body["root_topic_ids"] == [ids[a.z["id"]], ids[a.x["id"]]]
    assert len(body["topics"]) == 3
    roots = [t for t in a.client.get(f"{WS}/{a.ws['id']}/topics", headers=a.headers).json()["items"] if t["parent_id"] is None]
    assert [t["title"] for t in sorted(roots, key=lambda t: t["sort_order"])] == ["Z", "X", "A"]
    # Both X and Z copied: the X-Z relationship comes along too.
    assert {r["label"] for r in body["relationships"]} == {"inner", ""}


def test_copy_into_own_subtree_copies_the_original_only(a: Fixture) -> None:
    body = a.copy(a.ws["id"], source_topic_ids=[a.x["id"]], parent_id=a.y["id"]).json()
    assert len(body["topics"]) == 2
    assert [c["title"] for c in a.children(a.y["id"])] == ["X"]


def test_position_is_optional(a: Fixture) -> None:
    body = a.copy(a.ws["id"], source_topic_ids=[a.x["id"]]).json()
    copy = next(t for t in body["topics"] if t["id"] == body["root_topic_ids"][0])
    assert (copy["position_x"], copy["position_y"], copy["parent_id"]) == (300, 0, None)


def test_title_suffix_is_cut_to_the_title_limit(a: Fixture) -> None:
    long = a.post(f"{WS}/{a.ws['id']}/topics", {"title": "t" * 200})
    body = a.copy(a.ws["id"], source_topic_ids=[long["id"]], title_suffix=" (copy)").json()
    assert body["topics"][0]["title"] == "t" * 200


# --- Copy into another workspace (paste) ---------------------------------------------------------------


def test_paste_into_another_workspace_matches_or_creates_tags(client: TestClient, ada: dict[str, str], a: Fixture) -> None:
    b = a.post(WS, {"name": "B"})
    existing = a.post(f"{WS}/{b['id']}/tags", {"name": "rust", "color": "cyan"}, status=201)  # other case

    response = a.copy(b["id"], source_topic_ids=[a.x["id"]], parent_id=b["root_topic_id"], position={"x": 0, "y": 0})
    assert response.status_code == 201, response.text
    body = response.json()
    ids = body["id_map"]
    created = body["tags_created"]
    assert [(t["name"], t["color"], t["workspace_id"]) for t in created] == [("core", "amber", b["id"])]
    assert ids[a.rust["id"]] == existing["id"] and ids[a.core["id"]] == created[0]["id"]
    x_copy = next(t for t in body["topics"] if t["id"] == ids[a.x["id"]])
    assert x_copy["workspace_id"] == b["id"]
    assert x_copy["tag_ids"] == [existing["id"], created[0]["id"]]
    assert body["relationships"][0]["workspace_id"] == b["id"]

    # Workspace B now has exactly two tags; A is untouched.
    assert len(client.get(f"{WS}/{b['id']}/tags", headers=ada).json()["items"]) == 2
    assert len(client.get(f"{WS}/{a.ws['id']}/topics", headers=ada).json()["items"]) == 4

    # Pasting again reuses the tag created the first time.
    again = a.copy(b["id"], source_topic_ids=[a.x["id"]]).json()
    assert again["tags_created"] == []


def test_paste_reuses_a_tag_created_concurrently(db_session: Session, a: Fixture) -> None:
    """A tag of the same name inserted between our lookup and our insert: the
    savepoint keeps the transaction usable and we use theirs."""
    b = a.post(WS, {"name": "B"})
    repository = TagRepository(db_session)
    theirs = Tag(workspace_id=b["id"], name="Core", color="slate")
    repository.add(theirs)
    ours = Tag(workspace_id=b["id"], name="core", color="amber")
    assert repository.add_unless_taken(ours) is False
    assert repository.find_by_name(b["id"], "CORE").id == theirs.id  # session still usable


# --- Validation and isolation -------------------------------------------------------------------------------


def test_copy_validation(client: TestClient, ada: dict[str, str], grace: dict[str, str], a: Fixture) -> None:
    b = a.post(WS, {"name": "B"})
    missing = "00000000-0000-0000-0000-000000000000"
    assert field_errors(a.copy(a.ws["id"], source_topic_ids=[missing])) == ["source_topic_ids.0"]
    assert field_errors(a.copy(a.ws["id"], source_topic_ids=[a.x["id"], b["root_topic_id"]])) == ["source_topic_ids.1"]
    assert field_errors(a.copy(a.ws["id"], source_topic_ids=[a.x["id"], a.x["id"]])) == ["source_topic_ids"]
    assert field_errors(a.copy(a.ws["id"], source_topic_ids=[])) == ["source_topic_ids"]
    assert field_errors(a.copy(a.ws["id"], source_topic_ids=[a.x["id"]], parent_id=b["root_topic_id"])) == ["parent_id"]
    assert field_errors(a.copy(a.ws["id"], source_topic_ids=[a.x["id"]], title_suffix="x" * 51)) == ["title_suffix"]
    assert field_errors(a.copy(a.ws["id"], source_topic_ids=[a.x["id"]], position={"x": float("1e10"), "y": 0})) == [
        "position.x"
    ]

    # Another user's topics look missing; another user's workspace is not found.
    g = client.post(WS, json={"name": "G"}, headers=grace).json()
    assert field_errors(a.copy(a.ws["id"], source_topic_ids=[g["root_topic_id"]])) == ["source_topic_ids.0"]
    response = client.post(f"{WS}/{g['id']}/topics/copy", json={"source_topic_ids": [a.x["id"]]}, headers=ada)
    assert response.status_code == 404
    response = client.post(f"{WS}/{a.ws['id']}/topics/copy", json={"source_topic_ids": [a.x["id"]]}, headers=grace)
    assert response.status_code == 404
    assert client.post(f"{WS}/{a.ws['id']}/topics/copy", json={"source_topic_ids": [a.x["id"]]}).status_code == 401

    # Nothing was created by any of the failures.
    assert len(client.get(f"{WS}/{a.ws['id']}/topics", headers=ada).json()["items"]) == 4


def test_too_many_topics_is_rejected_before_copying_files(
    monkeypatch: pytest.MonkeyPatch, a: Fixture, storage: LocalStorage
) -> None:
    monkeypatch.setattr("app.modules.topic.v1.service.MAX_COPY_TOPICS", 1)
    assert field_errors(a.copy(a.ws["id"], source_topic_ids=[a.x["id"]])) == ["source_topic_ids"]
    assert len(stored_files(storage)) == 1


def test_failed_copy_removes_the_copied_files(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, a: Fixture, storage: LocalStorage
) -> None:
    def broken(self: object, rows: object) -> None:
        raise RuntimeError("database failure after the files were copied")

    monkeypatch.setattr("app.modules.relationship.repository.RelationshipRepository.add_many", broken)
    assert a.copy(a.ws["id"], source_topic_ids=[a.x["id"]]).status_code == 500
    assert len(stored_files(storage)) == 1  # only the original's file
    assert len(client.get(f"{WS}/{a.ws['id']}/topics", headers=a.headers).json()["items"]) == 4


def test_attachment_with_missing_file_is_skipped(a: Fixture, storage: LocalStorage) -> None:
    for path in stored_files(storage):
        path.unlink()
    body = a.copy(a.ws["id"], source_topic_ids=[a.x["id"]]).json()
    assert body["skipped_attachment_ids"] == [a.file["id"]]
    assert a.file["id"] not in body["id_map"]
    assert [x["kind"] for x in body["attachments"]] == ["link"]


# --- Duplicate workspace ---------------------------------------------------------------------------------------


def test_duplicate_workspace(client: TestClient, ada: dict[str, str], a: Fixture, storage: LocalStorage) -> None:
    client.patch(f"{WS}/{a.ws['id']}", json={"is_starred": True}, headers=ada)
    client.post(f"{WS}/{a.ws['id']}/open", headers=ada)
    client.put(f"{WS}/{a.ws['id']}/canvas/viewport", json={"x": 10, "y": 20, "zoom": 0.5}, headers=ada)

    response = client.post(f"{WS}/{a.ws['id']}/duplicate", headers=ada)
    assert response.status_code == 201, response.text
    copy = response.json()
    assert copy["name"] == "A (copy)" and copy["id"] != a.ws["id"]
    assert (copy["is_starred"], copy["is_archived"], copy["last_opened_at"]) == (False, False, None)
    assert copy["created_at"] == copy["updated_at"]

    def contents(workspace_id: str) -> dict:  # type: ignore[type-arg]
        topics = client.get(f"{WS}/{workspace_id}/topics", headers=ada).json()["items"]
        tags = {t["id"]: t["name"] for t in client.get(f"{WS}/{workspace_id}/tags", headers=ada).json()["items"]}
        titles = {t["id"]: t["title"] for t in topics}
        return {
            "topics": sorted(
                (t["title"], titles.get(t["parent_id"]), t["sort_order"], t["position_x"], t["position_y"],
                 t["is_collapsed"], t["direction"], tuple(tags[x] for x in t["tag_ids"]))
                for t in topics
            ),
            "tags": sorted(tags.values()),
            "relationships": sorted(
                (titles[r["source_topic_id"]], titles[r["target_topic_id"]], r["relationship_type"], r["label"])
                for r in client.get(f"{WS}/{workspace_id}/relationships", headers=ada).json()["items"]
            ),
            "notes": sorted(
                (titles[t["id"]], n["title"])
                for t in topics
                for n in client.get(f"{TOPICS}/{t['id']}/notes", headers=ada).json()["items"]
            ),
        }

    assert contents(copy["id"]) == contents(a.ws["id"])
    assert "unused" in contents(copy["id"])["tags"]  # every tag, used or not
    assert client.get(f"{WS}/{copy['id']}/canvas/viewport", headers=ada).json()["zoom"] == 0.5
    assert len(stored_files(storage)) == 2

    # Deleting the original keeps the copy's file.
    assert client.delete(f"{WS}/{a.ws['id']}", headers=ada).status_code == 204
    assert len(stored_files(storage)) == 1


def test_duplicate_workspace_with_a_name_and_limits(
    client: TestClient, ada: dict[str, str], grace: dict[str, str], monkeypatch: pytest.MonkeyPatch, a: Fixture
) -> None:
    named = client.post(f"{WS}/{a.ws['id']}/duplicate", json={"name": "  Rust 2  "}, headers=ada).json()
    assert named["name"] == "Rust 2"
    long = client.post(WS, json={"name": "n" * 100}, headers=ada).json()
    assert client.post(f"{WS}/{long['id']}/duplicate", headers=ada).json()["name"] == "n" * 100
    assert field_errors(client.post(f"{WS}/{a.ws['id']}/duplicate", json={"name": ""}, headers=ada)) == ["name"]
    assert client.post(f"{WS}/{a.ws['id']}/duplicate", headers=grace).status_code == 404

    monkeypatch.setattr("app.modules.workspace.v1.service.MAX_COPY_TOPICS", 3)
    response = client.post(f"{WS}/{a.ws['id']}/duplicate", headers=ada)
    assert response.status_code == 422 and "too large" in response.json()["message"]


def test_duplicate_empty_workspace(client: TestClient, ada: dict[str, str]) -> None:
    ws = client.post(WS, json={"name": "Empty"}, headers=ada).json()
    client.delete(f"{TOPICS}/{ws['root_topic_id']}", headers=ada)
    copy = client.post(f"{WS}/{ws['id']}/duplicate", headers=ada)
    assert copy.status_code == 201
    assert client.get(f"{WS}/{copy.json()['id']}/topics", headers=ada).json()["total"] == 0


def test_failed_duplicate_removes_copied_files_and_the_workspace(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, a: Fixture, storage: LocalStorage
) -> None:
    def broken(self: object, rows: object) -> None:
        raise RuntimeError("database failure after the files were copied")

    monkeypatch.setattr("app.modules.relationship.repository.RelationshipRepository.add_many", broken)
    assert client.post(f"{WS}/{a.ws['id']}/duplicate", headers=a.headers).status_code == 500
    assert len(stored_files(storage)) == 1
    assert client.get(WS, headers=a.headers).json()["total"] == 1
