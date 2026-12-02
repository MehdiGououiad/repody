"""Verify Keycloak access tokens and derive the caller's tenant scope."""

from collections.abc import Sequence, Set
from dataclasses import dataclass
from functools import lru_cache

import jwt

_CLIENT_PREFIX = "client-"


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
    require_client_group: bool,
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
    client = min(
        (name for name in groups if name.startswith(_CLIENT_PREFIX) and name != _CLIENT_PREFIX),
        default=None,
    )
    if require_client_group and client is None and "platform_admin" not in roles:
        roles = frozenset()
    return KeycloakIdentity(subject=str(claims["sub"]), roles=roles, client=client)
