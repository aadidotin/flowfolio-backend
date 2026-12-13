"""Workspaces API: CRUD, listing, timestamps and ownership isolation."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.modules.user.model import User
from app.modules.workspace.model import Workspace

WS = "/api/v1/workspaces"


@pytest.fixture
def ada(auth_headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return auth_headers("ada@example.com")


@pytest.fixture
def grace(auth_headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return auth_headers("grace@example.com")


def create(client: TestClient, headers: dict[str, str], **fields: object) -> dict:  # type: ignore[type-arg]
    response = client.post(WS, json={"name": "Workspace", **fields}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def names(response) -> list[str]:  # type: ignore[no-untyped-def]
    assert response.status_code == 200, response.text
    return [w["name"] for w in response.json()["items"]]


# --- Create ---------------------------------------------------------------------------------


def test_create_applies_defaults(client: TestClient, ada: dict[str, str]) -> None:
    body = create(client, ada, name="  Learning Rust  ")
    assert body["name"] == "Learning Rust"
    assert body["description"] == ""
    assert body["icon"] == "🗂️"
    assert body["color"] == "blue"
    assert body["is_starred"] is False and body["is_archived"] is False
    assert body["last_opened_at"] is None
    assert body["created_at"] == body["updated_at"]
    assert "owner_id" not in body


def test_create_with_all_fields(client: TestClient, ada: dict[str, str]) -> None:
    body = create(client, ada, name="Bio", description="Cells", icon="🧬", color="emerald")
    assert (body["description"], body["icon"], body["color"]) == ("Cells", "🧬", "emerald")


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        ({"name": "   "}, "name"),
        ({"name": "x" * 101}, "name"),
        ({"name": "ok", "color": "purple"}, "color"),
        ({"name": "ok", "icon": ""}, "icon"),
        ({"name": "ok", "description": "x" * 1001}, "description"),
        ({"name": "ok", "owner_id": str(uuid.uuid4())}, "owner_id"),
        ({}, "name"),
    ],
)
def test_create_validation(client: TestClient, ada: dict[str, str], payload: dict, field: str) -> None:  # type: ignore[type-arg]
    response = client.post(WS, json=payload, headers=ada)
    assert response.status_code == 422
    assert [e["field"] for e in response.json()["errors"]] == [field]


def test_create_sets_owner_to_current_user(client: TestClient, ada: dict[str, str], db_session: Session) -> None:
    body = create(client, ada)
    owner_email = db_session.exec(
        select(User.email).join(Workspace, Workspace.owner_id == User.id).where(Workspace.id == uuid.UUID(body["id"]))
    ).one()
    assert owner_email == "ada@example.com"


# --- List --------------------------------------------------------------------------------------


def test_list_returns_only_own_workspaces(client: TestClient, ada: dict[str, str], grace: dict[str, str]) -> None:
    create(client, ada, name="Ada's")
    create(client, grace, name="Grace's")
    assert names(client.get(WS, headers=ada)) == ["Ada's"]
    assert names(client.get(WS, headers=grace)) == ["Grace's"]


def test_list_filters_archived_and_starred(client: TestClient, ada: dict[str, str]) -> None:
    plain = create(client, ada, name="Plain")
    starred = create(client, ada, name="Starred")
    archived = create(client, ada, name="Archived")
    client.patch(f"{WS}/{starred['id']}", json={"is_starred": True}, headers=ada)
    client.patch(f"{WS}/{archived['id']}", json={"is_archived": True, "is_starred": True}, headers=ada)

    assert sorted(names(client.get(WS, headers=ada))) == ["Plain", "Starred"]
    assert names(client.get(WS, params={"starred": True}, headers=ada)) == ["Starred"]
    assert names(client.get(WS, params={"starred": False}, headers=ada)) == ["Plain"]
    assert names(client.get(WS, params={"archived": True}, headers=ada)) == ["Archived"]
    assert plain["id"]


def test_list_opened_filter_and_sort(client: TestClient, ada: dict[str, str]) -> None:
    first = create(client, ada, name="First")
    second = create(client, ada, name="Second")
    create(client, ada, name="Never opened")
    client.post(f"{WS}/{second['id']}/open", headers=ada)
    client.post(f"{WS}/{first['id']}/open", headers=ada)
    recent = client.get(WS, params={"opened": True, "sort": "opened"}, headers=ada)
    assert names(recent) == ["First", "Second"]
    assert names(client.get(WS, params={"opened": False}, headers=ada)) == ["Never opened"]


def test_list_sorting(client: TestClient, ada: dict[str, str]) -> None:
    banana = create(client, ada, name="banana")
    create(client, ada, name="Apple")
    create(client, ada, name="cherry")
    assert names(client.get(WS, params={"sort": "name"}, headers=ada)) == ["Apple", "banana", "cherry"]
    assert names(client.get(WS, params={"sort": "created"}, headers=ada)) == ["cherry", "Apple", "banana"]
    # Editing banana makes it the most recently updated.
    client.patch(f"{WS}/{banana['id']}", json={"description": "yellow"}, headers=ada)
    assert names(client.get(WS, params={"sort": "updated"}, headers=ada))[0] == "banana"


def test_list_search_is_case_insensitive_and_literal(client: TestClient, ada: dict[str, str]) -> None:
    create(client, ada, name="Rust notes", description="Systems programming")
    create(client, ada, name="Cooking", description="100% butter")
    create(client, ada, name="Other_thing")
    assert names(client.get(WS, params={"q": "rUST"}, headers=ada)) == ["Rust notes"]
    assert names(client.get(WS, params={"q": "PROGRAMMING"}, headers=ada)) == ["Rust notes"]
    # % and _ are matched literally, not as wildcards.
    assert names(client.get(WS, params={"q": "%"}, headers=ada)) == ["Cooking"]
    assert names(client.get(WS, params={"q": "_"}, headers=ada)) == ["Other_thing"]


def test_list_pagination(client: TestClient, ada: dict[str, str]) -> None:
    for name in ("a", "b", "c", "d", "e"):
        create(client, ada, name=name)
    page = client.get(WS, params={"sort": "name", "limit": 2, "offset": 2}, headers=ada).json()
    assert [w["name"] for w in page["items"]] == ["c", "d"]
    assert (page["total"], page["limit"], page["offset"]) == (5, 2, 2)


@pytest.mark.parametrize(
    "params", [{"limit": 0}, {"limit": 101}, {"offset": -1}, {"sort": "random"}, {"q": "x" * 101}]
)
def test_list_rejects_bad_query_params(client: TestClient, ada: dict[str, str], params: dict) -> None:  # type: ignore[type-arg]
    assert client.get(WS, params=params, headers=ada).status_code == 422


# --- Get / update / open / delete -----------------------------------------------------------------


def test_get_own_workspace(client: TestClient, ada: dict[str, str]) -> None:
    created = create(client, ada)
    response = client.get(f"{WS}/{created['id']}", headers=ada)
    assert response.status_code == 200
    created.pop("root_topic_id")  # only part of the create response
    assert response.json() == created


def test_get_unknown_and_malformed_ids(client: TestClient, ada: dict[str, str]) -> None:
    missing = client.get(f"{WS}/{uuid.uuid4()}", headers=ada)
    assert missing.status_code == 404
    assert missing.json() == {"message": "Workspace not found"}
    assert client.get(f"{WS}/not-a-uuid", headers=ada).status_code == 422


def test_update_details_bumps_updated_at(client: TestClient, ada: dict[str, str]) -> None:
    created = create(client, ada)
    response = client.patch(
        f"{WS}/{created['id']}", json={"name": "Renamed", "color": "rose", "icon": "🚀"}, headers=ada
    )
    assert response.status_code == 200
    body = response.json()
    assert (body["name"], body["color"], body["icon"]) == ("Renamed", "rose", "🚀")
    assert body["updated_at"] > created["updated_at"]


@pytest.mark.parametrize("patch", [{"is_starred": True}, {"is_archived": True}, {"name": "Workspace"}, {}])
def test_star_archive_and_no_op_do_not_bump_updated_at(client: TestClient, ada: dict[str, str], patch: dict) -> None:  # type: ignore[type-arg]
    created = create(client, ada)
    body = client.patch(f"{WS}/{created['id']}", json=patch, headers=ada).json()
    assert body["updated_at"] == created["updated_at"]
    for field, value in patch.items():
        assert body[field] == value


@pytest.mark.parametrize(
    ("patch", "field"),
    [({"name": None}, "name"), ({"is_starred": None}, "is_starred"), ({"color": "pink"}, "color"),
     ({"last_opened_at": "2020-01-01T00:00:00Z"}, "last_opened_at")],
)
def test_update_validation(client: TestClient, ada: dict[str, str], patch: dict, field: str) -> None:  # type: ignore[type-arg]
    created = create(client, ada)
    response = client.patch(f"{WS}/{created['id']}", json=patch, headers=ada)
    assert response.status_code == 422
    assert [e["field"] for e in response.json()["errors"]] == [field]


def test_open_sets_last_opened_without_bumping_updated_at(client: TestClient, ada: dict[str, str]) -> None:
    created = create(client, ada)
    body = client.post(f"{WS}/{created['id']}/open", headers=ada).json()
    assert body["last_opened_at"] is not None and body["last_opened_at"] >= created["created_at"]
    assert body["updated_at"] == created["updated_at"]


def test_delete_workspace(client: TestClient, ada: dict[str, str]) -> None:
    created = create(client, ada)
    response = client.delete(f"{WS}/{created['id']}", headers=ada)
    assert response.status_code == 204
    assert client.get(f"{WS}/{created['id']}", headers=ada).status_code == 404
    assert client.delete(f"{WS}/{created['id']}", headers=ada).status_code == 404


def test_deleting_user_deletes_their_workspaces(client: TestClient, ada: dict[str, str], db_session: Session) -> None:
    create(client, ada)
    db_session.delete(db_session.exec(select(User)).one())
    db_session.flush()
    assert db_session.exec(select(Workspace)).all() == []


# --- Isolation: another user's workspace behaves as if it does not exist ------------------------------


def test_cannot_touch_another_users_workspace(
    client: TestClient, ada: dict[str, str], grace: dict[str, str]
) -> None:
    theirs = create(client, ada, name="Ada's secret")
    url = f"{WS}/{theirs['id']}"
    attempts = [
        client.get(url, headers=grace),
        client.patch(url, json={"name": "pwned"}, headers=grace),
        client.post(f"{url}/open", headers=grace),
        client.delete(url, headers=grace),
    ]
    for response in attempts:
        assert response.status_code == 404
        assert response.json() == {"message": "Workspace not found"}
    # Untouched for the owner.
    body = client.get(url, headers=ada).json()
    assert body["name"] == "Ada's secret" and body["last_opened_at"] is None


@pytest.mark.parametrize(
    ("method", "path"),
    [("get", ""), ("post", ""), ("get", "/{id}"), ("patch", "/{id}"), ("post", "/{id}/open"), ("delete", "/{id}")],
)
def test_all_endpoints_require_auth(client: TestClient, method: str, path: str) -> None:
    response = client.request(method, WS + path.format(id=uuid.uuid4()), json={})
    assert response.status_code == 401
