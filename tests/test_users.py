"""Users API: the current user's profile."""

from fastapi.testclient import TestClient

from tests.conftest import bearer

ME = "/api/v1/users/me"


def _auth(register, login) -> dict[str, str]:  # type: ignore[no-untyped-def]
    register()
    return bearer(login()["access_token"])


def test_get_me_returns_profile(client: TestClient, register, login) -> None:  # type: ignore[no-untyped-def]
    created = register()
    response = client.get(ME, headers=bearer(login()["access_token"]))
    assert response.status_code == 200
    assert response.json() == created


def test_get_me_only_sees_own_account(client: TestClient, register, login) -> None:  # type: ignore[no-untyped-def]
    register(email="ada@example.com", full_name="Ada")
    register(email="grace@example.com", full_name="Grace")
    grace = login(email="grace@example.com")
    assert client.get(ME, headers=bearer(grace["access_token"])).json()["email"] == "grace@example.com"


def test_patch_me_updates_name(client: TestClient, register, login) -> None:  # type: ignore[no-untyped-def]
    created = register()
    headers = bearer(login()["access_token"])
    response = client.patch(ME, json={"full_name": "  Ada King "}, headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body["full_name"] == "Ada King"
    assert body["updated_at"] > created["updated_at"]
    assert client.get(ME, headers=headers).json()["full_name"] == "Ada King"


def test_patch_me_with_empty_body_changes_nothing(client: TestClient, register, login) -> None:  # type: ignore[no-untyped-def]
    register()
    headers = bearer(login()["access_token"])
    before = client.get(ME, headers=headers).json()
    response = client.patch(ME, json={}, headers=headers)
    assert response.status_code == 200
    assert response.json() == before


def test_patch_me_rejects_null_blank_and_unknown_fields(client: TestClient, register, login) -> None:  # type: ignore[no-untyped-def]
    headers = _auth(register, login)
    for payload, field in (
        ({"full_name": None}, "full_name"),
        ({"full_name": "   "}, "full_name"),
        ({"email": "new@example.com"}, "email"),
    ):
        response = client.patch(ME, json=payload, headers=headers)
        assert response.status_code == 422, payload
        assert [e["field"] for e in response.json()["errors"]] == [field]


def test_patch_me_requires_auth(client: TestClient) -> None:
    assert client.patch(ME, json={"full_name": "X"}).status_code == 401

