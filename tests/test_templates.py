"""Templates: layout, catalogue validation, GET /templates, creating workspaces
from templates, and the sample workspaces seeded at registration."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func
from sqlmodel import Session, select

from app.core.config import settings
from app.modules.template import samples
from app.modules.template.catalog import CATALOG, GUIDE_TEMPLATE_ID, LISTED_TEMPLATE_IDS, load_catalog
from app.modules.topic.layout import COLUMN_GAP, ROOT_GAP, ROW_GAP, LayoutItem, layout_tree
from app.modules.user.model import User
from tests.conftest import last_code
from app.modules.workspace.model import Workspace

WS = "/api/v1/workspaces"
TOPICS = "/api/v1/topics"


@pytest.fixture
def ada(auth_headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return auth_headers("ada@example.com")


def field_errors(response) -> list[str]:  # type: ignore[no-untyped-def]
    assert response.status_code == 422, response.text
    return [e["field"] for e in response.json()["errors"]]


def topics_of(client: TestClient, headers: dict[str, str], workspace_id: str) -> list[dict]:  # type: ignore[type-arg]
    return client.get(f"{WS}/{workspace_id}/topics", headers=headers).json()["items"]


# --- Layout (unit) ------------------------------------------------------------------------------


def test_layout_stacks_leaves_and_centres_parents() -> None:
    # a(b, c) and a second root d; children listed out of order on purpose.
    items = [
        LayoutItem("c", "a", 1),
        LayoutItem("a", None, 0),
        LayoutItem("b", "a", 0),
        LayoutItem("d", None, 1),
    ]
    positions = layout_tree(items)
    assert positions["b"] == (COLUMN_GAP, 0.0)
    assert positions["c"] == (COLUMN_GAP, ROW_GAP)
    assert positions["a"] == (0.0, ROW_GAP / 2)
    assert positions["d"] == (0.0, 2 * ROW_GAP + ROOT_GAP)


def test_layout_handles_deep_trees_without_recursion() -> None:
    items = [LayoutItem(0, None, 0)] + [LayoutItem(i, i - 1, 0) for i in range(1, 5000)]
    positions = layout_tree(items)
    assert positions[4999] == (4999 * COLUMN_GAP, 0.0)
    assert positions[0] == (0.0, 0.0)


# --- Catalogue validation (unit) -----------------------------------------------------------------


def minimal(**overrides: object) -> dict:  # type: ignore[type-arg]
    template = {
        "id": "demo",
        "name": "Demo",
        "description": "",
        "icon": "📁",
        "color": "blue",
        "category": "Test",
        "roots": [{"title": "Root", "children": [{"title": "Child"}]}],
        "relations": [],
    }
    template.update(overrides)
    return template


def write_catalog(directory: Path, *templates: dict) -> None:  # type: ignore[type-arg]
    for tid in (*LISTED_TEMPLATE_IDS, GUIDE_TEMPLATE_ID):
        (directory / f"{tid}.json").write_text(json.dumps(minimal(id=tid)))
    for template in templates:
        (directory / f"{template['id']}.json").write_text(json.dumps(template))


def test_shipped_catalogue_is_valid() -> None:
    assert set(LISTED_TEMPLATE_IDS) | {GUIDE_TEMPLATE_ID} == set(CATALOG)
    assert len(CATALOG["programming"].nodes) == 17
    assert len(CATALOG["pkm"].roots) == 3


@pytest.mark.parametrize(
    ("template", "message"),
    [
        (minimal(roots=[{"title": "A", "children": [{"title": "A"}]}]), "unique within a template"),
        (minimal(relations=[{"from": "Root", "to": "Nope", "type": "uses"}]), "unknown topic"),
        (minimal(relations=[{"from": "Root", "to": "Root", "type": "uses"}]), "to itself"),
        (
            minimal(
                relations=[
                    {"from": "Root", "to": "Child", "type": "uses"},
                    {"from": "Child", "to": "Root", "type": "uses"},
                ]
            ),
            "Duplicate relation",
        ),
        (minimal(relations=[{"from": "Root", "to": "Child", "type": "likes"}]), "type"),
        (minimal(roots=[{"title": "R", "tags": ["api", "API"]}]), "unique (ignoring case)"),
        (minimal(roots=[{"title": "R", "tags": ["x" * 33]}]), "tags"),
        (minimal(roots=[{"title": "R", "links": [{"title": "x", "url": "javascript:alert(1)"}]}]), "http"),
        (minimal(roots=[{"title": "R", "notes": [{"title": "n", "content": {"type": "para"}}]}]), "TipTap"),
        (minimal(roots=[{"title": "R", "colour": "blue"}]), "colour"),
        (minimal(color="pink"), "color"),
        (minimal(roots=[]), "roots"),
    ],
)
def test_invalid_templates_are_rejected_at_load(tmp_path: Path, template: dict, message: str) -> None:  # type: ignore[type-arg]
    write_catalog(tmp_path, template)
    with pytest.raises(ValueError, match="demo.json") as excinfo:
        load_catalog(tmp_path)
    assert message in str(excinfo.value)


def test_file_name_must_match_id_and_listed_templates_must_exist(tmp_path: Path) -> None:
    write_catalog(tmp_path)
    (tmp_path / "other.json").write_text(json.dumps(minimal(id="different")))
    with pytest.raises(ValueError, match="must match"):
        load_catalog(tmp_path)

    (tmp_path / "other.json").unlink()
    (tmp_path / "pkm.json").unlink()
    with pytest.raises(ValueError, match="missing"):
        load_catalog(tmp_path)


# --- GET /templates --------------------------------------------------------------------------------


def test_list_templates(client: TestClient, ada: dict[str, str]) -> None:
    response = client.get("/api/v1/templates", headers=ada)
    assert response.status_code == 200
    items = response.json()["items"]
    assert [t["id"] for t in items] == list(LISTED_TEMPLATE_IDS)  # guide not listed
    programming = items[0]
    assert programming["name"] == "Programming Knowledge Base"
    assert programming["category"] == "Engineering"
    assert programming["topic_count"] == 17
    assert programming["relationship_count"] == 5
    preview = programming["preview"]
    assert len(preview) == 17
    assert [p["key"] for p in preview] == list(range(17))
    assert preview[0]["parent_key"] is None
    assert all(p["parent_key"] < p["key"] for p in preview[1:])  # parents first
    pkm = next(t for t in items if t["id"] == "pkm")
    assert sum(p["parent_key"] is None for p in pkm["preview"]) == 3


def test_templates_require_authentication(client: TestClient) -> None:
    assert client.get("/api/v1/templates").status_code == 401


# --- Creating from a template -----------------------------------------------------------------------


def test_create_workspace_from_template(client: TestClient, ada: dict[str, str]) -> None:
    response = client.post(
        WS, json={"name": "Computer Science", "icon": "💻", "color": "violet", "template_id": "programming"}, headers=ada
    )
    assert response.status_code == 201, response.text
    workspace = response.json()
    assert workspace["name"] == "Computer Science"
    assert workspace["color"] == "violet"
    assert workspace["created_at"] == workspace["updated_at"]

    topics = topics_of(client, ada, workspace["id"])
    assert len(topics) == 17
    assert {t["direction"] for t in topics} == {None}
    by_title = {t["title"]: t for t in topics}
    root = by_title["Programming"]
    assert workspace["root_topic_id"] == root["id"]
    assert root["parent_id"] is None
    assert root["icon"] == "💻" and root["color"] == "blue"
    backend = by_title["Backend Development"]
    assert backend["parent_id"] == root["id"]
    assert (backend["position_x"], root["position_x"]) == (COLUMN_GAP, 0.0)
    # Sibling order follows the template.
    children = client.get(f"{TOPICS}/{root['id']}/children", headers=ada).json()["items"]
    assert [c["sort_order"] for c in children] == list(range(len(children)))

    tags = client.get(f"{WS}/{workspace['id']}/tags", headers=ada).json()["items"]
    assert len(tags) == 3
    assert {t["color"] for t in tags} == {"blue", "violet", "emerald"}  # rotation in order of first use
    tagged = [t for t in topics if t["tag_ids"]]
    assert tagged

    notes = [
        n
        for t in topics
        for n in client.get(f"{TOPICS}/{t['id']}/notes", headers=ada).json()["items"]
    ]
    assert {n["title"] for n in notes} == {"Request lifecycle", "Why Python"}
    lifecycle = next(n for n in notes if n["title"] == "Request lifecycle")
    assert "public/index.php" in lifecycle["content_text"]
    assert lifecycle["content"]["content"][0]["type"] == "heading"

    relationships = client.get(f"{WS}/{workspace['id']}/relationships", headers=ada).json()["items"]
    assert len(relationships) == 5
    for link in relationships:
        assert link["direction"] == ("none" if link["relationship_type"] == "related" else "forward")
        assert link["line_style"] == "dashed"

    links = [
        a
        for t in topics
        for a in client.get(f"{TOPICS}/{t['id']}/attachments", headers=ada).json()["items"]
    ]
    assert len(links) == 1 and links[0]["kind"] == "link" and links[0]["value"].startswith("https://")


def test_template_with_several_roots_returns_the_first(client: TestClient, ada: dict[str, str]) -> None:
    workspace = client.post(WS, json={"name": "Mine", "template_id": "pkm"}, headers=ada).json()
    roots = [t for t in topics_of(client, ada, workspace["id"]) if t["parent_id"] is None]
    assert [r["sort_order"] for r in sorted(roots, key=lambda r: r["sort_order"])] == [0, 1, 2]
    first = min(roots, key=lambda r: r["sort_order"])
    assert workspace["root_topic_id"] == first["id"]


def test_template_content_is_searchable(client: TestClient, ada: dict[str, str]) -> None:
    client.post(WS, json={"name": "Bio", "template_id": "study-notes"}, headers=ada)
    result = client.get("/api/v1/search", params={"q": "flashcards"}, headers=ada).json()
    assert [hit["topic"]["title"] for hit in result["topics"]] == ["Exam prep"]


def test_unknown_template_is_rejected_and_nothing_is_created(client: TestClient, ada: dict[str, str]) -> None:
    assert field_errors(client.post(WS, json={"name": "X", "template_id": "nope"}, headers=ada)) == ["template_id"]
    assert client.get(WS, headers=ada).json()["total"] == 0


def test_blank_workspace_still_gets_a_single_root(client: TestClient, ada: dict[str, str]) -> None:
    workspace = client.post(WS, json={"name": "Blank"}, headers=ada).json()
    topics = topics_of(client, ada, workspace["id"])
    assert [t["id"] for t in topics] == [workspace["root_topic_id"]]
    assert topics[0]["title"] == "Blank"


# --- Sample data at registration --------------------------------------------------------------------


@pytest.fixture
def with_samples(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "SAMPLE_DATA_ON_REGISTER", True)


@pytest.mark.usefixtures("with_samples")
def test_new_account_gets_sample_workspaces(client: TestClient, auth_headers) -> None:  # type: ignore[no-untyped-def]
    ada = auth_headers("ada@example.com")
    page = client.get(WS, headers=ada).json()
    assert [w["name"] for w in page["items"]] == ["Getting started"]
    (guide,) = page["items"]
    assert guide["is_starred"]
    assert guide["last_opened_at"] is None
    assert len(topics_of(client, ada, guide["id"])) == len(CATALOG[GUIDE_TEMPLATE_ID].nodes)
    notes = client.get("/api/v1/search", params={"q": "checklist"}, headers=ada).json()
    assert any(hit["topic"]["title"] == "Notes & resources" for hit in notes["topics"])

    # Each account gets its own copy.
    grace = auth_headers("grace@example.com")
    assert client.get(WS, headers=grace).json()["total"] == 1
    assert client.get(WS, headers=ada).json()["total"] == 1


@pytest.mark.usefixtures("with_samples")
def test_failed_seeding_rolls_back_the_account(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object) -> None:
        raise RuntimeError("seed failed")

    monkeypatch.setattr("app.modules.auth.v1.service.add_sample_workspaces", broken)
    body = {"email": "ada@example.com", "password": "correct-horse-battery", "full_name": "Ada"}
    ticket = client.post("/api/v1/auth/register", json=body).json()["signup_ticket"]
    confirm = {"signup_ticket": ticket, "code": last_code()}
    assert client.post("/api/v1/auth/register/confirm", json=confirm).status_code == 500
    assert db_session.exec(select(func.count()).select_from(User)).one() == 0
    assert db_session.exec(select(func.count()).select_from(Workspace)).one() == 0

    # The sign-up is still pending: the same code works once seeding does.
    monkeypatch.setattr("app.modules.auth.v1.service.add_sample_workspaces", samples.add_sample_workspaces)
    assert client.post("/api/v1/auth/register/confirm", json=confirm).status_code == 201


def test_samples_can_be_turned_off(client: TestClient, auth_headers) -> None:  # type: ignore[no-untyped-def]
    ada = auth_headers("ada@example.com")
    assert client.get(WS, headers=ada).json()["total"] == 0
