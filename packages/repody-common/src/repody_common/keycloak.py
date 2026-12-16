"""Verify Keycloak access tokens and derive the caller's tenant scope."""

from collections.abc import Sequence, Set
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

import jwt

CLIENT_GROUP_PREFIX = "client-"

# "shared": several client companies on one installation; every identity but a platform admin
# must belong to exactly one client group, or it gets no role (fail closed). "single": one client
# per installation, so an identity without a group sees that client's data.
Tenancy = Literal["shared", "single"]


class InvalidTokenError(Exception):
    """Raised when a bearer token fails verification."""


@dataclass(frozen=True, slots=True)
class KeycloakIdentity:
    subject: str
    roles: frozenset[str]
    client: str | None
    name: str | None = None


@lru_cache
def _jwks(url: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(url, cache_keys=True, timeout=5)


def verify_keycloak_identity(
    token: str,
    *,
    issuer: str | None,
    jwks_url: str | None,
    audience: str | None,
    allowed_roles: Set[str],
    tenancy: Tenancy,
    issuer_aliases: Sequence[str] = (),
) -> KeycloakIdentity:
    """Verify the signature and map allowed realm roles to the configured tenant scope."""
    expected_issuer = (issuer or "").rstrip("/")
    allowed_issuers = [
        item
        for item in dict.fromkeys((expected_issuer, *(a.rstrip("/") for a in issuer_aliases)))
        if item
    ]
    issuer_param: str | list[str] = (
        allowed_issuers[0] if len(allowed_issuers) == 1 else (allowed_issuers or expected_issuer)
    )
    key_url = jwks_url or f"{expected_issuer}/protocol/openid-connect/certs"
    try:
        key = _jwks(key_url).get_signing_key_from_jwt(token).key
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            issuer=issuer_param,
            audience=audience,
            options={"verify_aud": bool(audience), "require": ["sub", "exp"]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidTokenError(str(exc)) from exc
    if claims.get("typ") != "Bearer":
        raise InvalidTokenError("Not an access token.")

    realm_access = claims.get("realm_access")
    claimed_roles = realm_access.get("roles", []) if isinstance(realm_access, dict) else []
    roles = (
        frozenset(role for role in claimed_roles if isinstance(role, str)) & allowed_roles
        if isinstance(claimed_roles, list)
        else frozenset()
    )
    claimed_groups = claims.get("groups")
    groups = (
        (
            group.strip("/").rsplit("/", 1)[-1].lower()
            for group in claimed_groups
            if isinstance(group, str)
        )
        if isinstance(claimed_groups, list)
        else ()
    )
    clients = sorted(
        {
            name
            for name in groups
            if name.startswith(CLIENT_GROUP_PREFIX) and name != CLIENT_GROUP_PREFIX
        }
    )
    name = next(
        (value for claim in ("name", "preferred_username") if (value := claims.get(claim))), None
    )
    name = name[:255] if isinstance(name, str) else None
    # A platform admin's scope is the whole platform: a client group does not narrow it.
    if "platform_admin" in roles:
        return KeycloakIdentity(subject=str(claims["sub"]), roles=roles, client=None, name=name)
    # Multiple client groups are invalid even in single mode (never fall back to None/unscoped).
    # In shared mode, a user outside any client company also gets no role (fail closed).
    if len(clients) > 1 or (tenancy == "shared" and len(clients) != 1):
        roles = frozenset()
        client = None
    else:
        client = clients[0] if len(clients) == 1 else None
    return KeycloakIdentity(subject=str(claims["sub"]), roles=roles, client=client, name=name)
