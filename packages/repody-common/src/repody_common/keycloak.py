"""Verify Keycloak access tokens and derive the caller's tenant scope."""

import os
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import jwt

CLIENT_GROUP_PREFIX = "client-"

# "shared": several client companies on one installation; every identity but a platform admin
# must belong to exactly one client group, or it gets no role (fail closed). "single": one client
# per installation, so an identity without a group sees that client's data.
Tenancy = Literal["shared", "single"]


def reject_deprecated_tenancy_env(
    prefix: str,
    data: Any,
    *,
    env_file: Path | str | None = ".env",
) -> Any:
    """Refuse the removed ``*REQUIRE_CLIENT_GROUP`` setting unless ``*TENANCY`` is also set."""
    if isinstance(data, Mapping) and "require_client_group" in data and "tenancy" not in data:
        raise ValueError(
            f"{prefix}REQUIRE_CLIENT_GROUP was replaced by {prefix}TENANCY ('shared' or 'single')."
        )
    old_var = f"{prefix}REQUIRE_CLIENT_GROUP"
    new_var = f"{prefix}TENANCY"
    if (isinstance(data, Mapping) and "tenancy" in data) or new_var in os.environ:
        return data
    if old_var in os.environ:
        raise ValueError(f"{old_var} was replaced by {new_var} ('shared' or 'single').")
    if env_file:
        path = Path(env_file)
        if path.is_file():
            env_keys = {
                line.strip().split("=", 1)[0].strip()
                for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.strip().startswith("#") and "=" in line
            }
            if old_var in env_keys and new_var not in env_keys:
                raise ValueError(f"{old_var} was replaced by {new_var} ('shared' or 'single').")
    return data


class InvalidTokenError(Exception):
    """Raised when a bearer token fails verification."""


@dataclass(frozen=True, slots=True)
class KeycloakIdentity:
    subject: str
    roles: frozenset[str]
    client: str | None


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
    # A platform admin's scope is the whole platform: a client group does not narrow it.
    if "platform_admin" in roles:
        return KeycloakIdentity(subject=str(claims["sub"]), roles=roles, client=None)
    # Multiple client groups are invalid even in single mode (never fall back to None/unscoped).
    # In shared mode, a user outside any client company also gets no role (fail closed).
    if len(clients) > 1 or (tenancy == "shared" and len(clients) != 1):
        roles = frozenset()
        client = None
    else:
        client = clients[0] if len(clients) == 1 else None
    return KeycloakIdentity(subject=str(claims["sub"]), roles=roles, client=client)
