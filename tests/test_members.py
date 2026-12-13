"""Sharing a workspace: members, invites, roles and per-person state
(docs/Collaboration_Design.md §3-5)."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import Session, select

from app.core import email
from app.core.config import settings
from app.core.security import hash_token
from app.maintenance import purge_sharing_data
from app.modules.member.model import WorkspaceInvite

WS = "/api/v1/workspaces"
INVITES = "/api/v1/invites"


def token_of(created: dict) -> str:  # type: ignore[type-arg]
    return created["invite_url"].rsplit("/", 1)[1]


def invite(client: TestClient, owner: dict, workspace_id: str, address: str, role: str = "editor") -> dict:  # type: ignore[type-arg]
    response = client.post(f"{WS}/{workspace_id}/invites", json={"email": address, "role": role}, headers=owner)
    assert response.status_code == 201, response.text
    return response.json()


def join(client: TestClient, owner: dict, workspace_id: str, headers: dict, address: str, role: str) -> dict:  # type: ignore[type-arg]
    response = client.post(f"{INVITES}/{token_of(invite(client, owner, workspace_id, address, role))}/accept", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def people(auth_headers):  # type: ignore[no-untyped-def]
    return SimpleNamespace(
        ada=auth_headers("ada@example.com", "Ada"),
        bob=auth_headers("bob@example.com", "Bob"),
        cy=auth_headers("cy@example.com", "Cy"),
        dan=auth_headers("dan@example.com", "Dan"),
    )


@pytest.fixture
def ws(client: TestClient, people) -> dict:  # type: ignore[no-untyped-def,type-arg]
    response = client.post(WS, json={"name": "Shared"}, headers=people.ada)
    assert response.status_code == 201
    return response.json()


@pytest.fixture
def team(client: TestClient, people, ws):  # type: ignore[no-untyped-def]
    """ada owns `ws`; bob is an editor and cy a viewer."""
    join(client, people.ada, ws["id"], people.bob, "bob@example.com", "editor")
    join(client, people.ada, ws["id"], people.cy, "cy@example.com", "viewer")
    return people


def members(client: TestClient, headers: dict, workspace_id: str) -> dict:  # type: ignore[type-arg]
    response = client.get(f"{WS}/{workspace_id}/members", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


# --- Inviting and joining ---------------------------------------------------------------------------------------------


def test_invite_emails_a_link_and_accepting_joins(client: TestClient, people, ws) -> None:  # type: ignore[no-untyped-def]
    created = invite(client, people.ada, ws["id"], "  Bob@Example.com ", "editor")
    assert created["invite"]["email"] == "bob@example.com"
    assert created["invite"]["role"] == "editor"
    assert created["invite_url"].startswith(f"{settings.FRONTEND_URL}/invite/")
    message = email.console_messages[-1]
    assert message.to == "bob@example.com" and message.subject == "Ada invited you to “Shared”"
    assert created["invite_url"] in message.text and "can edit" in message.text

    preview = client.get(f"{INVITES}/{token_of(created)}").json()  # no sign-in
    assert preview == {
        "status": "pending",
        "email": "bob@example.com",
        "role": "editor",
        "workspace": {"id": ws["id"], "name": "Shared", "icon": ws["icon"], "color": ws["color"]},
        "invited_by": {"full_name": "Ada"},
    }

    response = client.post(f"{INVITES}/{token_of(created)}/accept", headers=people.bob)
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == ws["id"] and body["role"] == "editor" and body["my_color"] == 1
    assert body["owner"]["full_name"] == "Ada" and body["member_count"] == 2
    assert client.get(f"{INVITES}/{token_of(created)}").json()["status"] == "accepted"
    # Accepting again (a double click) is fine.
    assert client.post(f"{INVITES}/{token_of(created)}/accept", headers=people.bob).status_code == 200


def test_member_list(client: TestClient, team, ws) -> None:  # type: ignore[no-untyped-def]
    body = members(client, team.ada, ws["id"])
    assert [(m["full_name"], m["role"], m["color"]) for m in body["members"]] == [
        ("Ada", "owner", 0),
        ("Bob", "editor", 1),
        ("Cy", "viewer", 2),
    ]
    assert body["members"][1]["email"] == "bob@example.com" and body["limit"] == 3
    assert members(client, team.cy, ws["id"])["members"] == body["members"]


def test_only_the_owner_sees_pending_invites(client: TestClient, people, ws) -> None:  # type: ignore[no-untyped-def]
    join(client, people.ada, ws["id"], people.bob, "bob@example.com", "editor")
    created = invite(client, people.ada, ws["id"], "cy@example.com", "viewer")
    owner_view = members(client, people.ada, ws["id"])
    assert [i["id"] for i in owner_view["invites"]] == [created["invite"]["id"]]
    assert owner_view["invites"][0]["email_status"] == "sent"  # sent right after the response
    assert members(client, people.bob, ws["id"])["invites"] == []


def test_failed_invite_email_is_reported(client: TestClient, people, ws, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    invite(client, people.ada, ws["id"], "bob@example.com")
    db_session.execute(text("UPDATE email_outbox SET sent_at = NULL, failed_at = now()"))
    assert members(client, people.ada, ws["id"])["invites"][0]["email_status"] == "failed"
    db_session.execute(text("UPDATE email_outbox SET failed_at = NULL"))
    assert members(client, people.ada, ws["id"])["invites"][0]["email_status"] == "queued"


def test_raw_token_is_never_stored(client: TestClient, people, ws, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    token = token_of(invite(client, people.ada, ws["id"], "bob@example.com"))
    stored = db_session.exec(select(WorkspaceInvite)).one()
    assert stored.token_hash == hash_token(token) and token not in stored.token_hash
    row = db_session.execute(text("SELECT * FROM workspace_invites")).one()
    assert token not in str(tuple(row))


def test_invite_checks(client: TestClient, team, ws) -> None:  # type: ignore[no-untyped-def]
    url = f"{WS}/{ws['id']}/invites"
    response = client.post(url, json={"email": "ada@example.com", "role": "editor"}, headers=team.ada)
    assert response.status_code == 422 and response.json()["errors"][0]["field"] == "email"
    response = client.post(url, json={"email": "BOB@example.com", "role": "viewer"}, headers=team.ada)
    assert response.status_code == 409 and response.json()["data"] == {"code": "already_member"}
    for payload in ({"email": "x@example.com", "role": "owner"}, {"email": "nope", "role": "editor"}):
        assert client.post(url, json=payload, headers=team.ada).status_code == 422


def test_cap_counts_pending_invites(client: TestClient, people, ws) -> None:  # type: ignore[no-untyped-def]
    invite(client, people.ada, ws["id"], "bob@example.com")
    invite(client, people.ada, ws["id"], "cy@example.com")
    response = client.post(f"{WS}/{ws['id']}/invites", json={"email": "dan@example.com", "role": "viewer"}, headers=people.ada)
    assert response.status_code == 409
    assert response.json()["data"] == {"code": "workspace_full", "limit": 3}
    # Inviting an already-invited address again replaces it, so it still fits.
    invite(client, people.ada, ws["id"], "cy@example.com", "viewer")


def test_expired_invites_dont_count(client: TestClient, people, ws, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    invite(client, people.ada, ws["id"], "bob@example.com")
    invite(client, people.ada, ws["id"], "cy@example.com")
    db_session.execute(text("UPDATE workspace_invites SET expires_at = now() - interval '1 second'"))
    invite(client, people.ada, ws["id"], "dan@example.com")
    assert [i["email"] for i in members(client, people.ada, ws["id"])["invites"]] == ["dan@example.com"]


def test_reinviting_replaces_the_old_link(client: TestClient, people, ws) -> None:  # type: ignore[no-untyped-def]
    old = invite(client, people.ada, ws["id"], "bob@example.com", "viewer")
    new = invite(client, people.ada, ws["id"], "bob@example.com", "editor")
    assert client.get(f"{INVITES}/{token_of(old)}").json()["status"] == "revoked"
    response = client.post(f"{INVITES}/{token_of(old)}/accept", headers=people.bob)
    assert response.status_code == 410 and response.json()["data"] == {"code": "invite_revoked"}
    assert client.post(f"{INVITES}/{token_of(new)}/accept", headers=people.bob).json()["role"] == "editor"


def test_resend_gives_a_new_link(client: TestClient, people, ws) -> None:  # type: ignore[no-untyped-def]
    old = invite(client, people.ada, ws["id"], "bob@example.com", "viewer")
    email.console_messages.clear()
    response = client.post(f"{WS}/{ws['id']}/invites/{old['invite']['id']}/resend", headers=people.ada)
    assert response.status_code == 200
    new = response.json()
    assert new["invite"]["role"] == "viewer" and token_of(new) != token_of(old)
    assert new["invite"]["expires_at"] >= old["invite"]["expires_at"]
    assert len(email.console_messages) == 1 and new["invite_url"] in email.console_messages[0].text
    assert client.get(f"{INVITES}/{token_of(old)}").json()["status"] == "revoked"
    # The replaced invite can't be resent or cancelled any more.
    assert client.post(f"{WS}/{ws['id']}/invites/{old['invite']['id']}/resend", headers=people.ada).status_code == 404
    assert client.delete(f"{WS}/{ws['id']}/invites/{old['invite']['id']}", headers=people.ada).status_code == 404


def test_cancelled_invite(client: TestClient, people, ws) -> None:  # type: ignore[no-untyped-def]
    created = invite(client, people.ada, ws["id"], "bob@example.com")
    assert client.delete(f"{WS}/{ws['id']}/invites/{created['invite']['id']}", headers=people.ada).status_code == 204
    assert members(client, people.ada, ws["id"])["invites"] == []
    response = client.post(f"{INVITES}/{token_of(created)}/accept", headers=people.bob)
    assert response.status_code == 410 and response.json()["data"] == {"code": "invite_revoked"}


def test_expired_invite(client: TestClient, people, ws, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    created = invite(client, people.ada, ws["id"], "bob@example.com")
    db_session.execute(text("UPDATE workspace_invites SET expires_at = now() - interval '1 second'"))
    assert client.get(f"{INVITES}/{token_of(created)}").json()["status"] == "expired"
    response = client.post(f"{INVITES}/{token_of(created)}/accept", headers=people.bob)
    assert response.status_code == 410 and response.json()["data"] == {"code": "invite_expired"}


def test_invite_only_works_for_its_address(client: TestClient, people, ws) -> None:  # type: ignore[no-untyped-def]
    created = invite(client, people.ada, ws["id"], "bob@example.com")
    response = client.post(f"{INVITES}/{token_of(created)}/accept", headers=people.cy)
    assert response.status_code == 403 and response.json()["data"] == {"code": "invite_email_mismatch"}
    assert client.get(f"{WS}/{ws['id']}", headers=people.cy).status_code == 404


def test_unknown_token(client: TestClient, people) -> None:  # type: ignore[no-untyped-def]
    assert client.get(f"{INVITES}/nope").status_code == 404
    assert client.post(f"{INVITES}/nope/accept", headers=people.bob).status_code == 404


def test_accept_when_full(client: TestClient, people, ws, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    join(client, people.ada, ws["id"], people.bob, "bob@example.com", "editor")
    cy = invite(client, people.ada, ws["id"], "cy@example.com")
    # Expired invites don't count, so dan can be invited; cy's then becomes valid again.
    db_session.execute(text("UPDATE workspace_invites SET expires_at = now() - interval '1 second' WHERE email = 'cy@example.com'"))
    dan = invite(client, people.ada, ws["id"], "dan@example.com")
    db_session.execute(text("UPDATE workspace_invites SET expires_at = now() + interval '1 day' WHERE email = 'cy@example.com'"))
    assert client.post(f"{INVITES}/{token_of(cy)}/accept", headers=people.cy).status_code == 200
    assert client.get(f"{INVITES}/{token_of(dan)}").json()["status"] == "full"
    response = client.post(f"{INVITES}/{token_of(dan)}/accept", headers=people.dan)
    assert response.status_code == 409 and response.json()["data"] == {"code": "workspace_full", "limit": 3}


def test_daily_invite_cap(client: TestClient, people, ws, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(settings, "INVITES_PER_DAY", 2)
    invite(client, people.ada, ws["id"], "bob@example.com")
    invite(client, people.ada, ws["id"], "bob@example.com")  # replacing counts too
    response = client.post(f"{WS}/{ws['id']}/invites", json={"email": "cy@example.com", "role": "viewer"}, headers=people.ada)
    assert response.status_code == 429
    assert 86000 < int(response.headers["retry-after"]) <= 86401


def test_only_the_owner_manages_invites(client: TestClient, team, ws) -> None:  # type: ignore[no-untyped-def]
    for headers in (team.bob, team.cy):
        response = client.post(f"{WS}/{ws['id']}/invites", json={"email": "x@example.com", "role": "viewer"}, headers=headers)
        assert response.status_code == 403 and response.json()["data"] == {"code": "role_required", "role": "owner"}
    response = client.post(f"{WS}/{ws['id']}/invites", json={"email": "x@example.com", "role": "viewer"}, headers=team.dan)
    assert response.status_code == 404


# --- Roles, leaving, removing -----------------------------------------------------------------------------------------


def test_owner_changes_roles(client: TestClient, team, ws) -> None:  # type: ignore[no-untyped-def]
    bob_id = members(client, team.ada, ws["id"])["members"][1]["user_id"]
    response = client.patch(f"{WS}/{ws['id']}/members/{bob_id}", json={"role": "viewer"}, headers=team.ada)
    assert response.status_code == 200 and response.json()["role"] == "viewer"
    response = client.patch(f"{WS}/{ws['id']}", json={"name": "Mine"}, headers=team.bob)
    assert response.status_code == 403 and response.json()["data"] == {"code": "role_required", "role": "editor"}
    assert client.get(f"{WS}/{ws['id']}", headers=team.bob).json()["role"] == "viewer"


def test_role_change_rules(client: TestClient, team, ws) -> None:  # type: ignore[no-untyped-def]
    ada_id, bob_id = (m["user_id"] for m in members(client, team.ada, ws["id"])["members"][:2])
    response = client.patch(f"{WS}/{ws['id']}/members/{ada_id}", json={"role": "editor"}, headers=team.ada)
    assert response.status_code == 409 and response.json()["data"] == {"code": "owner_role_fixed"}
    assert client.patch(f"{WS}/{ws['id']}/members/{bob_id}", json={"role": "owner"}, headers=team.ada).status_code == 422
    assert client.patch(f"{WS}/{ws['id']}/members/{bob_id}", json={"role": "viewer"}, headers=team.bob).status_code == 403
    unknown = "00000000-0000-0000-0000-000000000000"
    assert client.patch(f"{WS}/{ws['id']}/members/{unknown}", json={"role": "viewer"}, headers=team.ada).status_code == 404


def test_member_leaves_and_owner_removes(client: TestClient, team, ws) -> None:  # type: ignore[no-untyped-def]
    ada_id, bob_id, cy_id = (m["user_id"] for m in members(client, team.ada, ws["id"])["members"])
    # Only the owner removes others.
    response = client.delete(f"{WS}/{ws['id']}/members/{cy_id}", headers=team.bob)
    assert response.status_code == 403
    # The owner can't leave.
    response = client.delete(f"{WS}/{ws['id']}/members/{ada_id}", headers=team.ada)
    assert response.status_code == 409 and response.json()["data"] == {"code": "owner_cannot_leave"}
    # A viewer leaves; the owner removes the editor.
    assert client.delete(f"{WS}/{ws['id']}/members/{cy_id}", headers=team.cy).status_code == 204
    assert client.delete(f"{WS}/{ws['id']}/members/{bob_id}", headers=team.ada).status_code == 204
    assert client.get(f"{WS}/{ws['id']}", headers=team.bob).status_code == 404
    assert client.get(f"{WS}/{ws['id']}", headers=team.cy).status_code == 404
    assert [m["full_name"] for m in members(client, team.ada, ws["id"])["members"]] == ["Ada"]


def test_removing_a_member_frees_a_slot(client: TestClient, team, ws) -> None:  # type: ignore[no-untyped-def]
    response = client.post(f"{WS}/{ws['id']}/invites", json={"email": "dan@example.com", "role": "viewer"}, headers=team.ada)
    assert response.status_code == 409
    cy_id = members(client, team.ada, ws["id"])["members"][2]["user_id"]
    client.delete(f"{WS}/{ws['id']}/members/{cy_id}", headers=team.ada)
    body = join(client, team.ada, ws["id"], team.dan, "dan@example.com", "viewer")
    assert body["my_color"] == 2  # the slot cy had


def test_old_invite_link_doesnt_rejoin(client: TestClient, people, ws) -> None:  # type: ignore[no-untyped-def]
    created = invite(client, people.ada, ws["id"], "bob@example.com")
    client.post(f"{INVITES}/{token_of(created)}/accept", headers=people.bob)
    client.delete(f"{WS}/{ws['id']}/members/{members(client, people.ada, ws['id'])['members'][1]['user_id']}", headers=people.bob)
    response = client.post(f"{INVITES}/{token_of(created)}/accept", headers=people.bob)
    assert response.status_code == 410 and response.json()["data"] == {"code": "invite_used"}


# --- What each role may do --------------------------------------------------------------------------------------------


def root_topic(client: TestClient, headers: dict, ws: dict) -> dict:  # type: ignore[type-arg]
    return client.get(f"{WS}/{ws['id']}/topics", headers=headers).json()["items"][0]


def test_viewer_reads_but_cannot_write(client: TestClient, team, ws) -> None:  # type: ignore[no-untyped-def]
    root = root_topic(client, team.cy, ws)
    assert client.get(f"{WS}/{ws['id']}", headers=team.cy).json()["role"] == "viewer"
    response = client.post(f"{WS}/{ws['id']}/topics", json={"title": "x", "parent_id": root["id"]}, headers=team.cy)
    assert response.status_code == 403 and response.json()["data"] == {"code": "role_required", "role": "editor"}
    assert client.patch(f"/api/v1/topics/{root['id']}", json={"title": "x"}, headers=team.cy).status_code == 403
    assert client.post(f"/api/v1/topics/{root['id']}/notes", json={"title": "n"}, headers=team.cy).status_code == 403
    assert client.post(f"{WS}/{ws['id']}/duplicate", headers=team.cy).status_code == 403


def test_editor_writes_and_is_recorded(client: TestClient, team, ws) -> None:  # type: ignore[no-untyped-def]
    bob_id = members(client, team.ada, ws["id"])["members"][1]["user_id"]
    root = root_topic(client, team.bob, ws)
    topic = client.post(f"{WS}/{ws['id']}/topics", json={"title": "Bob's", "parent_id": root["id"]}, headers=team.bob).json()
    assert topic["updated_by"] == bob_id
    note = client.post(f"/api/v1/topics/{topic['id']}/notes", json={"title": "n"}, headers=team.bob).json()
    assert note["updated_by"] == bob_id and note["version"] == 1
    assert client.patch(f"{WS}/{ws['id']}", json={"name": "Renamed"}, headers=team.bob).json()["name"] == "Renamed"
    # Owner-only: delete.
    response = client.delete(f"{WS}/{ws['id']}", headers=team.bob)
    assert response.status_code == 403 and response.json()["data"]["role"] == "owner"
    # Duplicating makes a copy Bob owns alone.
    copy = client.post(f"{WS}/{ws['id']}/duplicate", headers=team.bob).json()
    assert copy["role"] == "owner" and copy["owner"]["full_name"] == "Bob" and copy["member_count"] == 1


def test_viewer_cannot_be_a_copy_source(client: TestClient, team, ws) -> None:  # type: ignore[no-untyped-def]
    root = root_topic(client, team.cy, ws)
    own = client.post(WS, json={"name": "Cy's"}, headers=team.cy).json()
    response = client.post(f"{WS}/{own['id']}/topics/copy", json={"source_topic_ids": [root["id"]]}, headers=team.cy)
    assert response.status_code == 403
    response = client.post(f"{WS}/{own['id']}/topics/copy", json={"source_topic_ids": [root["id"]]}, headers=team.dan)
    assert response.status_code == 404  # dan's own workspace doesn't exist for him either


def test_non_member_sees_nothing(client: TestClient, team, ws) -> None:  # type: ignore[no-untyped-def]
    root = root_topic(client, team.ada, ws)
    assert client.get(f"{WS}/{ws['id']}", headers=team.dan).status_code == 404
    assert client.get(f"/api/v1/topics/{root['id']}", headers=team.dan).status_code == 404
    assert client.get(f"{WS}/{ws['id']}/members", headers=team.dan).status_code == 404


# --- Per-person state -------------------------------------------------------------------------------------------------


def test_star_archive_and_open_are_per_person(client: TestClient, team, ws) -> None:  # type: ignore[no-untyped-def]
    client.patch(f"{WS}/{ws['id']}", json={"is_starred": True, "is_archived": True}, headers=team.cy)  # viewer may
    client.post(f"{WS}/{ws['id']}/open", headers=team.cy)
    mine = client.get(f"{WS}/{ws['id']}", headers=team.cy).json()
    assert mine["is_starred"] and mine["is_archived"] and mine["last_opened_at"] is not None
    theirs = client.get(f"{WS}/{ws['id']}", headers=team.ada).json()
    assert not theirs["is_starred"] and not theirs["is_archived"] and theirs["last_opened_at"] is None
    assert theirs["updated_at"] == ws["updated_at"]


def test_list_scopes(client: TestClient, team, ws) -> None:  # type: ignore[no-untyped-def]
    client.post(WS, json={"name": "Bob's own"}, headers=team.bob)

    def names(scope: str) -> list[str]:
        return sorted(w["name"] for w in client.get(WS, params={"scope": scope}, headers=team.bob).json()["items"])

    assert names("all") == ["Bob's own", "Shared"]
    assert names("owned") == ["Bob's own"]
    assert names("shared") == ["Shared"]


def test_folding_is_per_person(client: TestClient, team, ws) -> None:  # type: ignore[no-untyped-def]
    root = root_topic(client, team.ada, ws)
    url = f"/api/v1/topics/{root['id']}"
    response = client.patch(url, json={"is_collapsed": True}, headers=team.cy)  # viewer may fold
    assert response.status_code == 200 and response.json()["is_collapsed"] is True
    assert client.get(url, headers=team.cy).json()["is_collapsed"] is True
    assert client.get(url, headers=team.ada).json()["is_collapsed"] is False
    # Folding with any other change is an edit.
    assert client.patch(url, json={"is_collapsed": False, "title": "x"}, headers=team.cy).status_code == 403
    # Folding isn't an edit: nothing else changes.
    assert client.get(url, headers=team.ada).json()["updated_at"] == root["updated_at"]
    assert client.patch(url, json={"is_collapsed": False}, headers=team.cy).json()["is_collapsed"] is False


def test_leaving_clears_personal_state(client: TestClient, team, ws, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    root = root_topic(client, team.cy, ws)
    client.patch(f"/api/v1/topics/{root['id']}", json={"is_collapsed": True}, headers=team.cy)
    response = client.put(f"{WS}/{ws['id']}/canvas/viewport", json={"x": 1, "y": 2, "zoom": 1}, headers=team.cy)
    assert response.status_code == 200  # a viewer has their own view
    cy_id = members(client, team.ada, ws["id"])["members"][2]["user_id"]
    client.delete(f"{WS}/{ws['id']}/members/{cy_id}", headers=team.cy)
    assert db_session.execute(text("SELECT count(*) FROM topic_collapsed WHERE user_id = :u"), {"u": cy_id}).scalar_one() == 0
    assert db_session.execute(text("SELECT count(*) FROM workspace_viewports WHERE user_id = :u"), {"u": cy_id}).scalar_one() == 0


def test_search_and_tags_cover_shared_workspaces(client: TestClient, team, ws) -> None:  # type: ignore[no-untyped-def]
    root = root_topic(client, team.ada, ws)
    client.post(f"{WS}/{ws['id']}/topics", json={"title": "Quasar", "parent_id": root["id"]}, headers=team.ada)
    client.post(f"{WS}/{ws['id']}/tags", json={"name": "astro"}, headers=team.ada)
    hits = client.get("/api/v1/search", params={"q": "quasar"}, headers=team.cy).json()["topics"]
    assert [h["topic"]["title"] for h in hits] == ["Quasar"]
    assert hits[0]["workspace"]["role"] == "viewer"
    assert [t["name"] for t in client.get("/api/v1/tags", headers=team.cy).json()["items"]] == ["astro"]
    # Archived by cy: gone from cy's search and tags, not from ada's.
    client.patch(f"{WS}/{ws['id']}", json={"is_archived": True}, headers=team.cy)
    assert client.get("/api/v1/search", params={"q": "quasar"}, headers=team.cy).json()["topics"] == []
    assert client.get("/api/v1/tags", headers=team.cy).json()["items"] == []
    assert len(client.get("/api/v1/search", params={"q": "quasar"}, headers=team.ada).json()["topics"]) == 1
    assert client.get("/api/v1/search", params={"q": "quasar"}, headers=team.dan).json()["topics"] == []


# --- Note versions ----------------------------------------------------------------------------------------------------


def test_note_versions_prevent_overwriting(client: TestClient, team, ws) -> None:  # type: ignore[no-untyped-def]
    root = root_topic(client, team.ada, ws)
    note = client.post(f"/api/v1/topics/{root['id']}/notes", json={"title": "Plan"}, headers=team.ada).json()
    url = f"/api/v1/notes/{note['id']}"
    saved = client.patch(url, json={"title": "Bob's plan", "base_version": 1}, headers=team.bob)
    assert saved.status_code == 200 and saved.json()["version"] == 2
    stale = client.patch(url, json={"title": "Ada's plan", "base_version": 1}, headers=team.ada)
    assert stale.status_code == 409
    body = stale.json()["data"]
    assert body["code"] == "note_conflict" and body["note"]["title"] == "Bob's plan" and body["note"]["version"] == 2
    # Without base_version (older clients): saved.
    assert client.patch(url, json={"title": "Ada's plan"}, headers=team.ada).json()["version"] == 3
    # No real change: version stays.
    assert client.patch(url, json={"title": "Ada's plan", "base_version": 3}, headers=team.ada).json()["version"] == 3


# --- Maintenance ------------------------------------------------------------------------------------------------------


def test_maintenance_purges_old_invites_and_emails(client: TestClient, people, ws, db_session: Session) -> None:  # type: ignore[no-untyped-def]
    invite(client, people.ada, ws["id"], "bob@example.com")
    invite(client, people.ada, ws["id"], "bob@example.com")  # replaces (revokes) the first
    invite(client, people.ada, ws["id"], "cy@example.com")
    assert purge_sharing_data(db_session) == {"invites": 0, "emails": 0}
    db_session.execute(text("UPDATE workspace_invites SET revoked_at = now() - interval '31 days' WHERE revoked_at IS NOT NULL"))
    db_session.execute(text("UPDATE email_outbox SET sent_at = now() - interval '31 days' WHERE to_address = 'cy@example.com' AND invite_id IS NOT NULL"))
    assert purge_sharing_data(db_session) == {"invites": 1, "emails": 1}
    assert len(members(client, people.ada, ws["id"])["invites"]) == 2
