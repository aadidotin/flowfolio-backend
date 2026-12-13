"""Relationships API: validation, duplicate rule, re-pointing, cascades, isolation."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.modules.relationship.model import Relationship
from app.modules.relationship.v1.service import RelationshipService

WS = "/api/v1/workspaces"
TOPICS = "/api/v1/topics"
RELS = "/api/v1/relationships"


# --- Fixtures and helpers ----------------------------------------------------------------------------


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


def new_topic(client: TestClient, headers: dict[str, str], ws: dict, title: str, parent_id: str | None = None) -> str:  # type: ignore[type-arg]
    body = {"title": title, "parent_id": parent_id or ws["root_topic_id"]}
    response = client.post(f"{WS}/{ws['id']}/topics", json=body, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.fixture
def ws(client: TestClient, ada: dict[str, str]) -> dict:  # type: ignore[type-arg]
    return new_workspace(client, ada)


@pytest.fixture
def t(client: TestClient, ada: dict[str, str], ws: dict) -> dict[str, str]:  # type: ignore[type-arg]
    """Topic ids: A, B, C under the root."""
    return {name: new_topic(client, ada, ws, name) for name in ("A", "B", "C")}


def link(client: TestClient, headers: dict[str, str], ws: dict, source: str, target: str, **fields: object):  # type: ignore[no-untyped-def,type-arg]
    body = {"source_topic_id": source, "target_topic_id": target, **fields}
    return client.post(f"{WS}/{ws['id']}/relationships", json=body, headers=headers)


def created(response) -> dict:  # type: ignore[no-untyped-def,type-arg]
    assert response.status_code == 201, response.text
    return response.json()


def field_errors(response) -> list[str]:  # type: ignore[no-untyped-def]
    assert response.status_code == 422, response.text
    return [e["field"] for e in response.json()["errors"]]


def count(db_session: Session) -> int:
    return db_session.exec(select(func.count()).select_from(Relationship)).one()


def get_ws(client: TestClient, headers: dict[str, str], ws: dict) -> dict:  # type: ignore[type-arg]
    return client.get(f"{WS}/{ws['id']}", headers=headers).json()


# --- Create -----------------------------------------------------------------------------------------------------


def test_create_defaults(client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str]) -> None:  # type: ignore[type-arg]
    rel = created(link(client, ada, ws, t["A"], t["B"]))
    assert (rel["source_topic_id"], rel["target_topic_id"], rel["workspace_id"]) == (t["A"], t["B"], ws["id"])
    assert (rel["relationship_type"], rel["label"], rel["direction"], rel["line_style"], rel["color"]) == (
        "related", "", "forward", "dashed", None,
    )
    assert rel["created_at"] == rel["updated_at"]


def test_create_with_all_fields(client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str]) -> None:  # type: ignore[type-arg]
    rel = created(link(
        client, ada, ws, t["A"], t["B"], relationship_type="custom", label="  inspired by ",
        direction="both", line_style="solid", color="violet",
    ))
    assert (rel["relationship_type"], rel["label"], rel["direction"], rel["line_style"], rel["color"]) == (
        "custom", "inspired by", "both", "solid", "violet",
    )


def test_create_bumps_workspace(client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str]) -> None:  # type: ignore[type-arg]
    before = get_ws(client, ada, ws)["updated_at"]
    rel = created(link(client, ada, ws, t["A"], t["B"]))
    assert get_ws(client, ada, ws)["updated_at"] == rel["created_at"] > before


@pytest.mark.parametrize(
    ("fields", "field"),
    [
        ({"relationship_type": "loves"}, "relationship_type"),
        ({"direction": "sideways"}, "direction"),
        ({"line_style": "wavy"}, "line_style"),
        ({"color": "pink"}, "color"),
        ({"label": "x" * 101}, "label"),
        ({"workspace_id": str(uuid.uuid4())}, "workspace_id"),
    ],
)
def test_create_validation(client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str], fields: dict, field: str) -> None:  # type: ignore[type-arg]
    assert field_errors(link(client, ada, ws, t["A"], t["B"], **fields)) == [field]


def test_create_rejects_self_link(client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str]) -> None:  # type: ignore[type-arg]
    assert field_errors(link(client, ada, ws, t["A"], t["A"])) == ["target_topic_id"]


def test_create_rejects_topics_outside_the_workspace(client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str]) -> None:  # type: ignore[type-arg]
    other = new_workspace(client, ada, "Other")
    assert field_errors(link(client, ada, ws, t["A"], other["root_topic_id"])) == ["target_topic_id"]
    assert field_errors(link(client, ada, ws, str(uuid.uuid4()), t["A"])) == ["source_topic_id"]
    both = link(client, ada, ws, str(uuid.uuid4()), other["root_topic_id"])
    assert field_errors(both) == ["source_topic_id", "target_topic_id"]


# --- Duplicate rule -------------------------------------------------------------------------------------------------


def test_duplicate_same_direction_and_type(client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str]) -> None:  # type: ignore[type-arg]
    first = created(link(client, ada, ws, t["A"], t["B"], relationship_type="uses"))
    response = link(client, ada, ws, t["A"], t["B"], relationship_type="uses", label="different label")
    assert response.status_code == 409
    assert response.json() == {
        "message": "A relationship of this type already joins these two topics",
        "data": {"existing_relationship_id": first["id"]},
    }


def test_duplicate_reverse_direction_same_type(client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str]) -> None:  # type: ignore[type-arg]
    first = created(link(client, ada, ws, t["A"], t["B"], relationship_type="uses"))
    response = link(client, ada, ws, t["B"], t["A"], relationship_type="uses")
    assert response.status_code == 409
    assert response.json()["data"]["existing_relationship_id"] == first["id"]


def test_different_types_between_same_pair_are_allowed(client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str], db_session: Session) -> None:  # type: ignore[type-arg]
    created(link(client, ada, ws, t["A"], t["B"], relationship_type="uses"))
    created(link(client, ada, ws, t["B"], t["A"], relationship_type="depends-on"))
    created(link(client, ada, ws, t["A"], t["C"], relationship_type="uses"))
    assert count(db_session) == 3


# --- Read ----------------------------------------------------------------------------------------------------------------


def test_list_for_workspace_and_topic(client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str]) -> None:  # type: ignore[type-arg]
    ab = created(link(client, ada, ws, t["A"], t["B"]))
    ca = created(link(client, ada, ws, t["C"], t["A"]))
    bc = created(link(client, ada, ws, t["B"], t["C"]))
    everything = client.get(f"{WS}/{ws['id']}/relationships", headers=ada).json()
    assert ([r["id"] for r in everything["items"]], everything["total"]) == ([ab["id"], ca["id"], bc["id"]], 3)
    touching_a = client.get(f"{TOPICS}/{t['A']}/relationships", headers=ada).json()
    assert {r["id"] for r in touching_a["items"]} == {ab["id"], ca["id"]}  # outgoing and incoming
    assert client.get(f"{RELS}/{ab['id']}", headers=ada).json() == ab
    missing = client.get(f"{RELS}/{uuid.uuid4()}", headers=ada)
    assert (missing.status_code, missing.json()) == (404, {"message": "Relationship not found"})


# --- Update ------------------------------------------------------------------------------------------------------------------


def test_update_fields_and_clear_color(client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str]) -> None:  # type: ignore[type-arg]
    rel = created(link(client, ada, ws, t["A"], t["B"], color="rose"))
    response = client.patch(
        f"{RELS}/{rel['id']}",
        json={"label": "needs", "direction": "none", "line_style": "dotted", "color": None, "relationship_type": "depends-on"},
        headers=ada,
    )
    assert response.status_code == 200
    body = response.json()
    assert (body["label"], body["direction"], body["line_style"], body["color"], body["relationship_type"]) == (
        "needs", "none", "dotted", None, "depends-on",
    )
    assert body["updated_at"] > rel["updated_at"]
    assert get_ws(client, ada, ws)["updated_at"] == body["updated_at"]


def test_noop_update_changes_nothing(client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str]) -> None:  # type: ignore[type-arg]
    rel = created(link(client, ada, ws, t["A"], t["B"]))
    body = client.patch(f"{RELS}/{rel['id']}", json={"label": "", "direction": "forward"}, headers=ada).json()
    assert body == rel


def test_repoint_and_reverse(client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str]) -> None:  # type: ignore[type-arg]
    rel = created(link(client, ada, ws, t["A"], t["B"], relationship_type="uses"))
    moved = client.patch(f"{RELS}/{rel['id']}", json={"target_topic_id": t["C"]}, headers=ada).json()
    assert (moved["source_topic_id"], moved["target_topic_id"]) == (t["A"], t["C"])
    # Swapping ends (the web-UI's "reverse") is not a duplicate of itself.
    reversed_ = client.patch(
        f"{RELS}/{rel['id']}", json={"source_topic_id": t["C"], "target_topic_id": t["A"]}, headers=ada
    )
    assert reversed_.status_code == 200
    assert (reversed_.json()["source_topic_id"], reversed_.json()["target_topic_id"]) == (t["C"], t["A"])


def test_repoint_reruns_all_checks(client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str]) -> None:  # type: ignore[type-arg]
    uses = created(link(client, ada, ws, t["A"], t["B"], relationship_type="uses"))
    other = created(link(client, ada, ws, t["A"], t["C"], relationship_type="uses"))
    url = f"{RELS}/{other['id']}"
    assert field_errors(client.patch(url, json={"target_topic_id": t["A"]}, headers=ada)) == ["target_topic_id"]
    foreign = new_workspace(client, ada, "Foreign")
    assert field_errors(client.patch(url, json={"source_topic_id": foreign["root_topic_id"]}, headers=ada)) == ["source_topic_id"]
    duplicate = client.patch(url, json={"source_topic_id": t["B"], "target_topic_id": t["A"]}, headers=ada)
    assert (duplicate.status_code, duplicate.json()["data"]) == (409, {"existing_relationship_id": uses["id"]})
    # Changing only the type can also collide.
    retype = created(link(client, ada, ws, t["A"], t["B"], relationship_type="references"))
    assert client.patch(f"{RELS}/{retype['id']}", json={"relationship_type": "uses"}, headers=ada).status_code == 409
    # Nothing was changed by the failed attempts.
    assert client.get(url, headers=ada).json() == other


@pytest.mark.parametrize(
    ("patch", "field"),
    [
        ({"source_topic_id": None}, "source_topic_id"),
        ({"label": None}, "label"),
        ({"relationship_type": None}, "relationship_type"),
        ({"direction": "up"}, "direction"),
        ({"workspace_id": str(uuid.uuid4())}, "workspace_id"),
    ],
)
def test_update_validation(client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str], patch: dict, field: str) -> None:  # type: ignore[type-arg]
    rel = created(link(client, ada, ws, t["A"], t["B"]))
    assert field_errors(client.patch(f"{RELS}/{rel['id']}", json=patch, headers=ada)) == [field]


# --- Delete and cascades -------------------------------------------------------------------------------------------------------


def test_delete_relationship(client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str]) -> None:  # type: ignore[type-arg]
    rel = created(link(client, ada, ws, t["A"], t["B"]))
    before = get_ws(client, ada, ws)["updated_at"]
    assert client.delete(f"{RELS}/{rel['id']}", headers=ada).status_code == 204
    assert client.get(f"{RELS}/{rel['id']}", headers=ada).status_code == 404
    assert get_ws(client, ada, ws)["updated_at"] > before
    # Topics are untouched.
    assert client.get(f"{TOPICS}/{t['A']}", headers=ada).status_code == 200


def test_deleting_a_subtree_deletes_links_touching_any_of_it(
    client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str], db_session: Session  # type: ignore[type-arg]
) -> None:
    a_child = new_topic(client, ada, ws, "A child", parent_id=t["A"])
    created(link(client, ada, ws, t["B"], a_child))  # touches a descendant of A
    created(link(client, ada, ws, t["A"], t["C"]))  # touches A itself
    keep = created(link(client, ada, ws, t["B"], t["C"]))
    client.delete(f"{TOPICS}/{t['A']}", headers=ada)
    remaining = client.get(f"{WS}/{ws['id']}/relationships", headers=ada).json()["items"]
    assert [r["id"] for r in remaining] == [keep["id"]]
    assert count(db_session) == 1


def test_moving_a_topic_keeps_its_links(client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str]) -> None:  # type: ignore[type-arg]
    rel = created(link(client, ada, ws, t["A"], t["B"]))
    client.patch(f"{TOPICS}/{t['A']}/move", json={"parent_id": t["C"]}, headers=ada)
    assert client.get(f"{RELS}/{rel['id']}", headers=ada).json() == rel


def test_deleting_workspace_deletes_links(client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str], db_session: Session) -> None:  # type: ignore[type-arg]
    created(link(client, ada, ws, t["A"], t["B"]))
    client.delete(f"{WS}/{ws['id']}", headers=ada)
    assert count(db_session) == 0


# --- Isolation -----------------------------------------------------------------------------------------------------------------------


def test_other_user_cannot_reach_relationships(
    client: TestClient, ada: dict[str, str], grace: dict[str, str], ws: dict, t: dict[str, str]  # type: ignore[type-arg]
) -> None:
    rel = created(link(client, ada, ws, t["A"], t["B"]))
    url = f"{RELS}/{rel['id']}"
    for response in (
        client.get(url, headers=grace),
        client.patch(url, json={"label": "pwned"}, headers=grace),
        client.delete(url, headers=grace),
    ):
        assert (response.status_code, response.json()) == (404, {"message": "Relationship not found"})
    assert client.get(f"{TOPICS}/{t['A']}/relationships", headers=grace).status_code == 404
    for response in (client.get(f"{WS}/{ws['id']}/relationships", headers=grace), link(client, grace, ws, t["A"], t["B"])):
        assert (response.status_code, response.json()) == (404, {"message": "Workspace not found"})

    # Grace cannot link to, or re-point onto, Ada's topics from her own workspace.
    graces = new_workspace(client, grace, "Grace's")
    g1 = new_topic(client, grace, graces, "G1")
    assert field_errors(link(client, grace, graces, g1, t["A"])) == ["target_topic_id"]
    own = created(link(client, grace, graces, g1, graces["root_topic_id"]))
    assert field_errors(client.patch(f"{RELS}/{own['id']}", json={"target_topic_id": t["A"]}, headers=grace)) == ["target_topic_id"]
    assert client.get(url, headers=ada).json() == rel


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/api/v1/workspaces/{id}/relationships"),
        ("get", "/api/v1/workspaces/{id}/relationships"),
        ("get", "/api/v1/topics/{id}/relationships"),
        ("get", "/api/v1/relationships/{id}"),
        ("patch", "/api/v1/relationships/{id}"),
        ("delete", "/api/v1/relationships/{id}"),
    ],
)
def test_all_endpoints_require_auth(client: TestClient, method: str, path: str) -> None:
    assert client.request(method, path.format(id=uuid.uuid4()), json={}).status_code == 401


# --- Lost races: the database constraint fires and still maps to the right error -----------------------------------


def test_duplicate_caught_by_database_returns_409(
    client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str], monkeypatch: pytest.MonkeyPatch  # type: ignore[type-arg]
) -> None:
    first = created(link(client, ada, ws, t["A"], t["B"], relationship_type="uses"))
    monkeypatch.setattr(RelationshipService, "_check_not_duplicate", lambda *a, **k: None)
    response = link(client, ada, ws, t["B"], t["A"], relationship_type="uses")
    assert response.status_code == 409
    assert response.json()["data"] == {"existing_relationship_id": first["id"]}


def test_foreign_topic_caught_by_database_returns_422(
    client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str], monkeypatch: pytest.MonkeyPatch  # type: ignore[type-arg]
) -> None:
    other = new_workspace(client, ada, "Other")
    monkeypatch.setattr(RelationshipService, "_check_endpoints", lambda *a, **k: None)
    assert field_errors(link(client, ada, ws, t["A"], other["root_topic_id"])) == ["target_topic_id"]
    assert field_errors(link(client, ada, ws, other["root_topic_id"], t["A"])) == ["source_topic_id"]


# --- Database-level guarantees (raw SQL, bypassing the service) ---------------------------------------------------------


def _insert(db_session: Session, workspace_id: str, source: str, target: str, relationship_type: str = "uses") -> None:
    with db_session.begin_nested():
        db_session.execute(
            text(
                "INSERT INTO relationships (id, workspace_id, source_topic_id, target_topic_id, relationship_type,"
                " label, direction, line_style, created_at, updated_at)"
                " VALUES (:id, :ws, :s, :t, :type, '', 'forward', 'dashed', now(), now())"
            ),
            {"id": uuid.uuid4(), "ws": workspace_id, "s": source, "t": target, "type": relationship_type},
        )


def test_db_rejects_reverse_duplicate(ws: dict, t: dict[str, str], db_session: Session) -> None:  # type: ignore[type-arg]
    _insert(db_session, ws["id"], t["A"], t["B"])
    with pytest.raises(IntegrityError, match="uq_relationships_topic_pair_type"):
        _insert(db_session, ws["id"], t["B"], t["A"])
    _insert(db_session, ws["id"], t["B"], t["A"], relationship_type="related")  # other type is fine
    _insert(db_session, ws["id"], t["A"], t["C"])  # other pair is fine


def test_db_rejects_cross_workspace_endpoint(client: TestClient, ada: dict[str, str], ws: dict, t: dict[str, str], db_session: Session) -> None:  # type: ignore[type-arg]
    other = new_workspace(client, ada, "Other")
    with pytest.raises(IntegrityError, match="fk_relationships_target_topic_same_workspace"):
        _insert(db_session, ws["id"], t["A"], other["root_topic_id"])


def test_db_rejects_self_link(ws: dict, t: dict[str, str], db_session: Session) -> None:  # type: ignore[type-arg]
    with pytest.raises(IntegrityError, match="ck_relationships_not_self"):
        _insert(db_session, ws["id"], t["A"], t["A"])
