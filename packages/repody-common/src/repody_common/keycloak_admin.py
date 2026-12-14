"""Keycloak Admin REST API client shared by Core and the legacy IDP API."""

import asyncio
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx
import structlog
from pydantic import SecretStr

log = structlog.get_logger(__name__)

TIMEOUT_SECONDS = 10
TOKEN_MARGIN_SECONDS = 30  # refresh a little before Keycloak says the token expires
MEMBER_ROLE_CONCURRENCY = 10


class KeycloakError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass(frozen=True, slots=True)
class KcGroup:
    id: str
    name: str


@dataclass(frozen=True, slots=True)
class KcUser:
    id: str
    email: str
    first_name: str
    last_name: str
    enabled: bool
    created_ms: int
    realm_roles: frozenset[str]
    service_account: bool = False


class KeycloakAdmin:
    def __init__(
        self,
        issuer: str,
        *,
        client_id: str,
        client_secret: SecretStr,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        issuer = issuer.rstrip("/")
        base, sep, realm = issuer.rpartition("/realms/")
        if not sep or not base or not realm:
            raise ValueError(f"Keycloak issuer must include '/realms/<realm>': {issuer!r}")
        self._token_url = f"{issuer}/protocol/openid-connect/token"
        self._admin_url = f"{base}/admin/realms/{realm}"
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=TIMEOUT_SECONDS)
        self._client_id = client_id
        self._client_secret = client_secret
        self._token: tuple[str, float] | None = None
        self._token_lock = asyncio.Lock()

    async def _access_token(self, *, failed_token: str | None = None) -> str:
        if failed_token is None and self._token and self._token[1] > time.monotonic():
            return self._token[0]
        async with self._token_lock:
            if self._token and self._token[1] > time.monotonic() and self._token[0] != failed_token:
                return self._token[0]
            response = await self._client.post(
                self._token_url,
                data={
                    "grant_type": "client_credentials",
                    "client_id": self._client_id,
                    "client_secret": self._client_secret.get_secret_value(),
                },
            )
            if response.status_code != 200:
                log.error("keycloak_admin_token_failed", status=response.status_code)
                raise KeycloakError(502, "Keycloak refused Repody's admin account.")
            body = self._json(response, "token")
            expires = time.monotonic() + int(body.get("expires_in", 60)) - TOKEN_MARGIN_SECONDS
            self._token = (body["access_token"], expires)
            return self._token[0]

    @staticmethod
    def _json(response: httpx.Response, context: str) -> Any:
        try:
            return response.json()
        except ValueError as exc:
            log.exception(
                "keycloak_admin_invalid_json", context=context, status=response.status_code
            )
            raise KeycloakError(502, "Keycloak returned an unreadable response.") from exc

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        extra_headers = dict(kwargs.pop("headers", None) or {})
        try:
            token = await self._access_token()
            response = await self._client.request(
                method,
                f"{self._admin_url}{path}",
                headers={**extra_headers, "Authorization": f"Bearer {token}"},
                **kwargs,
            )
            if response.status_code == 401:
                token = await self._access_token(failed_token=token)
                response = await self._client.request(
                    method,
                    f"{self._admin_url}{path}",
                    headers={**extra_headers, "Authorization": f"Bearer {token}"},
                    **kwargs,
                )
        except httpx.HTTPError as exc:
            log.exception("keycloak_admin_unreachable", path=path)
            raise KeycloakError(502, "Keycloak did not answer; try again shortly.") from exc
        if response.status_code == 409:
            raise KeycloakError(409, "It already exists in Keycloak.")
        if response.status_code == 404:
            raise KeycloakError(404, "Not found in Keycloak.")
        if response.status_code >= 400:
            log.error(
                "keycloak_admin_failed", method=method, path=path, status=response.status_code
            )
            raise KeycloakError(502, f"Keycloak answered {response.status_code}.")
        return response

    async def group_page(
        self, prefix: str, *, first: int, limit: int
    ) -> tuple[list[KcGroup], int | None]:
        """List top-level tenant groups using Keycloak's native pagination."""
        response = await self._request(
            "GET",
            "/groups",
            params={
                "search": prefix,
                "briefRepresentation": "true",
                "populateHierarchy": "false",
                "first": first,
                "max": limit,
            },
        )
        found = self._json(response, "group_page")
        groups = [
            KcGroup(id=g["id"], name=g["name"])
            for g in found
            if g["name"].startswith(prefix) and g["path"] == f"/{g['name']}"
        ]
        return groups, first + limit if len(found) == limit else None

    async def group(self, name: str) -> KcGroup | None:
        try:
            response = await self._request("GET", f"/group-by-path/{quote(name, safe='')}")
        except KeycloakError as exc:
            if exc.status == 404:
                return None
            raise
        group = self._json(response, "group")
        return KcGroup(id=group["id"], name=group["name"])

    async def create_group(self, name: str) -> KcGroup:
        await self._request("POST", "/groups", json={"name": name})
        group = await self.group(name)
        if group is None:
            raise KeycloakError(502, "Keycloak did not create the group.")
        return group

    async def _roles(self, user_id: str) -> frozenset[str]:
        uid = quote(user_id, safe="")
        response = await self._request("GET", f"/users/{uid}/role-mappings/realm/composite")
        return frozenset(role["name"] for role in self._json(response, "roles"))

    def _user(self, body: dict[str, Any], roles: frozenset[str]) -> KcUser:
        return KcUser(
            id=body["id"],
            email=body.get("email") or body.get("username", ""),
            first_name=body.get("firstName", ""),
            last_name=body.get("lastName", ""),
            enabled=bool(body.get("enabled", True)),
            created_ms=int(body.get("createdTimestamp", 0)),
            realm_roles=roles,
            service_account=bool(body.get("serviceAccountClientId")),
        )

    async def members(
        self, group_id: str, *, roles: bool = True, first: int = 0, limit: int = 500
    ) -> list[KcUser]:
        """The group's users, with bounded concurrent realm-role lookups, or without them
        (``roles=False``: counts and states only)."""
        gid = quote(group_id, safe="")
        response = await self._request(
            "GET",
            f"/groups/{gid}/members",
            params={"briefRepresentation": "false", "first": first, "max": limit},
        )
        bodies = self._json(response, "members")
        if roles and bodies:
            sem = asyncio.Semaphore(MEMBER_ROLE_CONCURRENCY)

            async def _fetch_roles(uid: str) -> frozenset[str]:
                async with sem:
                    return await self._roles(uid)

            found = await asyncio.gather(*(_fetch_roles(b["id"]) for b in bodies))
        else:
            found = []
        return [
            self._user(body, found[i] if roles else frozenset()) for i, body in enumerate(bodies)
        ]

    async def user(self, user_id: str) -> KcUser:
        uid = quote(user_id, safe="")
        response = await self._request("GET", f"/users/{uid}")
        return self._user(self._json(response, "user"), await self._roles(user_id))

    async def user_groups(self, user_id: str) -> list[KcGroup]:
        uid = quote(user_id, safe="")
        response = await self._request("GET", f"/users/{uid}/groups")
        return [KcGroup(id=g["id"], name=g["name"]) for g in self._json(response, "user_groups")]

    async def find_user(self, email: str) -> KcUser | None:
        response = await self._request(
            "GET", "/users", params={"email": email, "exact": "true", "briefRepresentation": "true"}
        )
        found = [
            u
            for u in self._json(response, "find_user")
            if (u.get("email") or "").lower() == email.lower()
        ]
        return await self.user(found[0]["id"]) if found else None

    async def create_user(
        self, *, email: str, first_name: str, last_name: str, tenant: KcGroup | None = None
    ) -> str:
        payload = {
            "username": email,
            "email": email,
            "firstName": first_name,
            "lastName": last_name,
            "enabled": tenant is None,
            "emailVerified": tenant is None,
            "requiredActions": ["UPDATE_PASSWORD"],
        }
        if tenant is not None:
            # An interrupted invitation leaves a disabled account visible in the tenant.
            payload["groups"] = [f"/{tenant.name}"]
        response = await self._request(
            "POST",
            "/users",
            json=payload,
        )
        location = response.headers.get("Location", "").rstrip("/")
        user_id = location.rsplit("/", 1)[-1] if "/" in location else ""
        if not user_id:
            raise KeycloakError(502, "Keycloak did not return the created user location.")
        return user_id

    async def set_temporary_password(self, user_id: str, password: str) -> None:
        uid = quote(user_id, safe="")
        await self._request(
            "PUT",
            f"/users/{uid}/reset-password",
            json={"type": "password", "value": password, "temporary": True},
        )

    async def set_enabled(self, user_id: str, enabled: bool) -> None:
        uid = quote(user_id, safe="")
        body: dict[str, Any] = {"enabled": enabled}
        if enabled:
            body["emailVerified"] = True
        await self._request("PUT", f"/users/{uid}", json=body)

    async def logout(self, user_id: str) -> None:
        uid = quote(user_id, safe="")
        await self._request("POST", f"/users/{uid}/logout")

    async def leave(self, user_id: str, group_id: str) -> None:
        uid, gid = quote(user_id, safe=""), quote(group_id, safe="")
        await self._request("DELETE", f"/users/{uid}/groups/{gid}")

    async def set_role(self, user_id: str, role: str, managed: frozenset[str]) -> None:
        """Give the user ``role`` and none of the other ``managed`` realm roles. Only a managed
        role is given: Keycloak itself would let this account grant any realm role."""
        if role not in managed:
            raise KeycloakError(403, f"Repody does not give the role {role}.")
        uid = quote(user_id, safe="")
        path = f"/users/{uid}/role-mappings/realm"
        mapped = self._json(await self._request("GET", path), "role_mappings")
        match = None
        if not any(item["name"] == role for item in mapped):
            available = await self._request("GET", f"{path}/available")
            match = next(
                (item for item in self._json(available, "available_roles") if item["name"] == role),
                None,
            )
            if match is None:
                raise KeycloakError(403, f"Keycloak does not let Repody give the role {role}.")
        stale = [
            {"id": r["id"], "name": r["name"]}
            for r in mapped
            if r["name"] in managed and r["name"] != role
        ]
        # Add the replacement role before removing stale roles so a partial failure never
        # leaves the user without any managed role.
        if match is not None:
            await self._request("POST", path, json=[{"id": match["id"], "name": match["name"]}])
        if stale:
            await self._request("DELETE", path, json=stale)

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
