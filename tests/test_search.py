"""Search API: word-start matching, ranking (title > tag > description > note), snippets, filters, isolation."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import Session

WS = "/api/v1/workspaces"
TOPICS = "/api/v1/topics"
SEARCH = "/api/v1/search"


def doc(*paragraphs: str) -> dict:  # type: ignore[type-arg]
    return {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": p}]} for p in paragraphs]}


@pytest.fixture
def ada(auth_headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return auth_headers("ada@example.com")


@pytest.fixture
def grace(auth_headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return auth_headers("grace@example.com")


@pytest.fixture
def library(client: TestClient, ada: dict[str, str]) -> dict:  # type: ignore[type-arg]
    rust = client.post(WS, json={"name": "Rust Programming", "description": "Systems language notes"}, headers=ada).json()
    client.patch(f"{WS}/{rust['id']}", json={"is_starred": True}, headers=ada)
    go = client.post(WS, json={"name": "Go"}, headers=ada).json()

    def topic(ws: dict, title: str, description: str = "", parent: str | None = None) -> dict:  # type: ignore[type-arg]
        body = {"title": title, "description": description, "parent_id": parent or ws["root_topic_id"]}
        return client.post(f"{WS}/{ws['id']}/topics", json=body, headers=ada).json()

    t = {
        "own": topic(rust, "Ownership", "Each value has a single owner and is dropped at scope end."),
        "borrow": topic(rust, "Borrowing rules"),
        "life": topic(rust, "Lifetimes"),
        "ptr": topic(rust, "Smart pointers", "Box and Rc manage memory on the heap"),
        "cpp": topic(rust, "C++ (legacy)"),
        "cxx": topic(rust, "Cxx bindings"),
        "go": topic(go, "Goroutines", "borrow nothing, share by communicating"),
    }
    tag = client.post(f"{WS}/{rust['id']}/tags", json={"name": "memory-safety"}, headers=ada).json()
    client.post(f"{TOPICS}/{t['borrow']['id']}/tags/{tag['id']}", headers=ada)
    client.post(f"{TOPICS}/{t['life']['id']}/notes", json={"title": "Checker", "content": doc("Intro line.", "The borrow checker validates references")}, headers=ada)
    client.patch(f"{WS}/{go['id']}", json={"is_archived": True}, headers=ada)
    return {"rust": rust, "go": go, "t": t, "tag": tag}


def search(client: TestClient, headers: dict[str, str], q: str = "", **params: object) -> dict:  # type: ignore[type-arg]
    response = client.get(SEARCH, params={"q": q, **params}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def titles(body: dict) -> list[str]:  # type: ignore[type-arg]
    return [hit["topic"]["title"] for hit in body["topics"]]


# --- Matching ----------------------------------------------------------------------------------------------------------


def test_terms_match_at_word_starts_only(client: TestClient, ada: dict[str, str], library: dict) -> None:  # type: ignore[type-arg]
    body = search(client, ada, "OWN")
    assert body["terms"] == ["own"]
    assert titles(body) == ["Ownership"]
    assert body["topics"][0]["field"] == "title"
    assert titles(search(client, ada, "ship")) == []  # inside a word: no match


def test_every_term_must_match(client: TestClient, ada: dict[str, str], library: dict) -> None:  # type: ignore[type-arg]
    assert titles(search(client, ada, "rules borrow")) == ["Borrowing rules"]
    assert titles(search(client, ada, "rules ownership")) == []


def test_ranking_title_tag_description_note(client: TestClient, ada: dict[str, str], library: dict) -> None:  # type: ignore[type-arg]
    body = search(client, ada, "borrow")
    assert [(h["topic"]["title"], h["field"]) for h in body["topics"]] == [("Borrowing rules", "title"), ("Lifetimes", "note")]
    assert 100 < body["topics"][0]["score"] <= 105 and 25 < body["topics"][1]["score"] <= 30
    body = search(client, ada, "memory")
    assert [(h["topic"]["title"], h["field"]) for h in body["topics"]] == [("Borrowing rules", "tag"), ("Smart pointers", "description")]


def test_title_start_beats_title_word(client: TestClient, ada: dict[str, str], library: dict) -> None:  # type: ignore[type-arg]
    body = search(client, ada, "bindings")
    assert body["topics"][0]["score"] < 100  # a later word in the title: 80 + recency


def test_note_snippet_and_title(client: TestClient, ada: dict[str, str], library: dict) -> None:  # type: ignore[type-arg]
    [hit] = [h for h in search(client, ada, "checker")["topics"]]
    assert hit["topic"]["title"] == "Lifetimes" and hit["field"] == "note"
    assert hit["note_title"] == "Checker"
    assert hit["snippet"] == "Checker Intro line. The borrow checker validates references"


def test_description_snippet_and_weakest_field(client: TestClient, ada: dict[str, str], library: dict) -> None:  # type: ignore[type-arg]
    [hit] = search(client, ada, "owner scope")["topics"]
    assert (hit["topic"]["title"], hit["field"]) == ("Ownership", "description")
    assert "scope end" in hit["snippet"] and hit["note_title"] is None
    assert 140 < hit["score"] <= 145  # 100 (title start "Owner...") + 40 + recency


def test_special_characters_are_literal(client: TestClient, ada: dict[str, str], library: dict) -> None:  # type: ignore[type-arg]
    assert titles(search(client, ada, "c++")) == ["C++ (legacy)"]
    assert titles(search(client, ada, "(legacy")) == ["C++ (legacy)"]
    assert titles(search(client, ada, "c..")) == []  # "." is not "any character"
    assert titles(search(client, ada, "[")) == []
    assert titles(search(client, ada, "\\")) == []


def test_workspaces_are_searched_too(client: TestClient, ada: dict[str, str], library: dict) -> None:  # type: ignore[type-arg]
    body = search(client, ada, "rust")
    assert [(w["workspace"]["name"], w["score"]) for w in body["workspaces"]] == [("Rust Programming", 2.0)]
    assert titles(body) == ["Rust Programming"]  # the root topic
    assert [(w["workspace"]["name"], w["score"]) for w in search(client, ada, "systems")["workspaces"]] == [("Rust Programming", 1.0)]
    # Archived workspaces are listed, after the others.
    assert [w["workspace"]["name"] for w in search(client, ada)["workspaces"]] == ["Rust Programming", "Go"]


# --- Filters ---------------------------------------------------------------------------------------------------------------


def test_archived_workspaces_only_with_workspace_filter(client: TestClient, ada: dict[str, str], library: dict) -> None:  # type: ignore[type-arg]
    assert "Goroutines" not in titles(search(client, ada, "borrow"))
    body = search(client, ada, "borrow", workspace_id=library["go"]["id"])
    assert [(h["topic"]["title"], h["field"]) for h in body["topics"]] == [("Goroutines", "description")]
    assert body["topics"][0]["snippet"] == "borrow nothing, share by communicating"


def test_filters(client: TestClient, ada: dict[str, str], library: dict, db_session: Session) -> None:  # type: ignore[type-arg]
    assert titles(search(client, ada, has_notes=True)) == ["Lifetimes"]
    assert titles(search(client, ada, has_subtopics=True)) == ["Rust Programming"]
    assert titles(search(client, ada, tag=["MEMORY-SAFETY", "unknown"])) == ["Borrowing rules"]
    assert set(titles(search(client, ada, "borrow", starred=True))) == {"Borrowing rules", "Lifetimes"}
    client.patch(f"{WS}/{library['rust']['id']}", json={"is_starred": False}, headers=ada)
    assert titles(search(client, ada, "borrow", starred=True)) == []
    db_session.execute(text("UPDATE topics SET updated_at = now() - interval '30 days' WHERE id = :id"), {"id": library["t"]["borrow"]["id"]})
    assert titles(search(client, ada, "borrow", recent=True)) == ["Lifetimes"]


def test_empty_query_lists_by_last_edit(client: TestClient, ada: dict[str, str], library: dict) -> None:  # type: ignore[type-arg]
    client.patch(f"{TOPICS}/{library['t']['cxx']['id']}", json={"title": "Cxx bridge"}, headers=ada)
    body = search(client, ada)
    assert body["terms"] == [] and titles(body)[0] == "Cxx bridge"
    assert {h["field"] for h in body["topics"]} == {"filter"} and {h["score"] for h in body["topics"]} == {0.0}
    assert len(body["topics"]) == 7  # Rust's root + 6 topics; the archived workspace is left out
    assert len(search(client, ada, limit=2)["topics"]) == 2


def test_topic_hits_carry_tag_ids_and_workspace(client: TestClient, ada: dict[str, str], library: dict) -> None:  # type: ignore[type-arg]
    [hit] = search(client, ada, "rules")["topics"]
    assert hit["topic"]["tag_ids"] == [library["tag"]["id"]]
    assert hit["workspace"]["id"] == library["rust"]["id"]


@pytest.mark.parametrize(
    ("params", "field"),
    [({"q": " ".join(["a"] * 11)}, "q"), ({"q": "x" * 201}, "q"), ({"limit": 0}, "limit"), ({"limit": 101}, "limit"),
     ({"workspace_id": "nope"}, "workspace_id")],
)
def test_validation(client: TestClient, ada: dict[str, str], params: dict, field: str) -> None:  # type: ignore[type-arg]
    response = client.get(SEARCH, params=params, headers=ada)
    assert response.status_code == 422 and [e["field"] for e in response.json()["errors"]] == [field]


# --- Isolation and indexes --------------------------------------------------------------------------------------------------


def test_only_own_content_is_searched(client: TestClient, ada: dict[str, str], grace: dict[str, str], library: dict) -> None:  # type: ignore[type-arg]
    assert search(client, grace, "borrow") == {"terms": ["borrow"], "workspaces": [], "topics": []}
    assert search(client, grace, "borrow", workspace_id=library["rust"]["id"])["topics"] == []
    assert search(client, grace, tag=["memory-safety"])["topics"] == []


def test_requires_auth(client: TestClient) -> None:
    assert client.get(SEARCH, params={"q": "x"}).status_code == 401


@pytest.mark.parametrize(
    ("table", "column", "index"),
    [("topics", "title", "ix_topics_title_trgm"), ("topics", "description", "ix_topics_description_trgm"),
     ("notes", "title", "ix_notes_title_trgm"), ("notes", "content_text", "ix_notes_content_text_trgm")],
)
def test_trigram_indexes_serve_word_start_patterns(db_session: Session, table: str, column: str, index: str) -> None:
    db_session.execute(text("SET LOCAL enable_seqscan = off"))
    plan = db_session.execute(
        text(f"EXPLAIN SELECT 1 FROM {table} WHERE {column} ~* :p"), {"p": "(^|[[:space:]_/.(-])borrow"}
    ).scalars().all()
    assert any(index in line for line in plan), plan
