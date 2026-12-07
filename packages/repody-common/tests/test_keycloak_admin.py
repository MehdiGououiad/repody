"""The Keycloak admin client against a scripted Keycloak (httpx MockTransport)."""

import json

import httpx
import pytest
from pydantic import SecretStr

from repody_common.keycloak_admin import KeycloakAdmin, KeycloakError

ISSUER = "http://keycloak:8080/realms/repody"
ADMIN = "http://keycloak:8080/admin/realms/repody"


def keycloak(handler) -> KeycloakAdmin:
    return KeycloakAdmin(
        ISSUER,
        client_id="repody-admin",
        client_secret=SecretStr("test-client-credential"),
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


async def test_it_signs_in_once_and_creates_a_user():
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url).split("?")[0]))
        if request.url.path.endswith("/token"):
            form = dict(x.split("=") for x in request.content.decode().split("&"))
            assert form == {
                "grant_type": "client_credentials",
                "client_id": "repody-admin",
                "client_secret": "test-client-credential",
            }
            return httpx.Response(200, json={"access_token": "t", "expires_in": 300})
        assert request.headers["Authorization"] == "Bearer t"
        if request.method == "POST" and request.url.path.endswith("/users"):
            body = json.loads(request.content)
            assert body["requiredActions"] == ["UPDATE_PASSWORD"]
            return httpx.Response(201, headers={"Location": f"{ADMIN}/users/u-1"})
        return httpx.Response(204)

    kc = keycloak(handler)
    user_id = await kc.create_user(email="bob@acme.test", first_name="Bob", last_name="")
    await kc.set_temporary_password(user_id, "pw")
    assert user_id == "u-1"
    assert seen == [
        ("POST", f"{ISSUER}/protocol/openid-connect/token"),
        ("POST", f"{ADMIN}/users"),
        ("PUT", f"{ADMIN}/users/u-1/reset-password"),
    ]


async def test_keycloak_errors_become_clear_statuses():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "t", "expires_in": 300})
        return httpx.Response(409 if request.method == "POST" else 500)

    kc = keycloak(handler)
    with pytest.raises(KeycloakError) as conflict:
        await kc.create_user(email="bob@acme.test", first_name="", last_name="")
    assert conflict.value.status == 409
    with pytest.raises(KeycloakError) as broken:
        await kc.user("u-1")
    assert broken.value.status == 502


async def test_a_refused_admin_account_is_a_502():
    kc = keycloak(lambda _request: httpx.Response(401, json={"error": "unauthorized_client"}))
    with pytest.raises(KeycloakError, match="refused"):
        await kc.group_page("client-", first=0, limit=10)


async def test_retries_once_on_401_and_adds_new_role_before_deleting_stale():
    calls: list[tuple[str, str, str]] = []
    tokens = iter(["expired-token", "fresh-token"])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token"):
            tok = next(tokens)
            calls.append(("POST", "/token", tok))
            return httpx.Response(200, json={"access_token": tok, "expires_in": 300})
        auth = request.headers["Authorization"]
        calls.append((request.method, request.url.path.removeprefix("/admin/realms/repody"), auth))
        if auth == "Bearer expired-token":
            return httpx.Response(401)
        if request.method == "GET" and request.url.path.endswith("/role-mappings/realm"):
            return httpx.Response(200, json=[{"id": "r-old", "name": "viewer"}])
        if request.method == "GET" and request.url.path.endswith("/role-mappings/realm/available"):
            return httpx.Response(200, json=[{"id": "r-new", "name": "reviewer"}])
        return httpx.Response(204)

    kc = keycloak(handler)
    await kc.set_role("u-1", "reviewer", frozenset({"viewer", "reviewer"}))

    role_mutations = [
        (method, path)
        for method, path, _ in calls
        if path == "/users/u-1/role-mappings/realm" and method in ("POST", "DELETE")
    ]
    assert role_mutations == [
        ("POST", "/users/u-1/role-mappings/realm"),
        ("DELETE", "/users/u-1/role-mappings/realm"),
    ]
    assert sum(1 for _, path, _ in calls if path == "/token") == 2


async def test_set_enabled_marks_email_verified_and_missing_location_is_502():
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "t", "expires_in": 300})
        if request.method == "PUT" and request.url.path.endswith("/users/u-1"):
            bodies.append(json.loads(request.content))
            return httpx.Response(204)
        if request.method == "POST" and request.url.path.endswith("/users"):
            return httpx.Response(201)
        return httpx.Response(204)

    kc = keycloak(handler)
    await kc.set_enabled("u-1", True)
    await kc.set_enabled("u-1", False)
    assert bodies == [{"enabled": True, "emailVerified": True}, {"enabled": False}]

    with pytest.raises(KeycloakError) as exc:
        await kc.create_user(email="bob@acme.test", first_name="Bob", last_name="")
    assert exc.value.status == 502
