"""Who is calling: Keycloak users (JWT, verified via repody_common.keycloak) and
workflow API keys (stored as SHA-256 hashes)."""

import hashlib
import secrets
from dataclasses import dataclass

from repody_common.keycloak import InvalidTokenError as InvalidTokenError
from repody_common.keycloak import verify_keycloak_identity

from repody.schemas.platform import PERMISSIONS, Access, Permission
from repody.settings import get_settings

_VIEWER: frozenset[str] = frozenset({"workflow:read", "run:read"})
_OPERATOR = _VIEWER | {"workflow:write", "workflow:deploy", "run:execute", "metrics:read"}
_ADMIN = _OPERATOR | {"workflow:delete"}
_PLATFORM_ADMIN = _ADMIN | {"credits:grant", "clients:manage"}
ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "viewer": _VIEWER,
    "operator": _OPERATOR,
    "admin": _ADMIN,
    "platform_admin": _PLATFORM_ADMIN,
}


@dataclass(frozen=True, slots=True)
class User:
    subject: str
    roles: frozenset[str]
    # The client company the user belongs to (its Keycloak group, ``client-<name>``): they see
    # and change only its workflows and runs, and its credits pay for their runs.
    client: str | None = None

    def can(self, permission: Permission) -> bool:
        return any(permission in ROLE_PERMISSIONS.get(role, ()) for role in self.roles)

    def access(self) -> Access:
        granted: list[Permission] = [p for p in PERMISSIONS if self.can(p)]
        return Access(roles=sorted(self.roles), permissions=granted)

    @property
    def account(self) -> str | None:
        """Whose workflows and runs this user sees and changes (repody.app.scope): their client
        company; None (everything) for a platform admin and for users outside any client (a
        single-client installation)."""
        if "platform_admin" in self.roles:
            return None
        return self.client


DEV_USER = User(subject="dev-local", roles=frozenset({"platform_admin"}))
CLIENT_GROUP_PREFIX = "client-"


def user_from_token(token: str) -> User:
    """Verify a Keycloak access token (not an ID or refresh token: ``typ`` is Bearer) for the
    configured audience and apply AUDIT_TENANCY scoping."""
    settings = get_settings()
    identity = verify_keycloak_identity(
        token,
        issuer=settings.oidc_issuer,
        jwks_url=settings.oidc_jwks_url,
        audience=settings.oidc_audience,
        allowed_roles=ROLE_PERMISSIONS.keys(),
        tenancy=settings.tenancy,
        issuer_aliases=settings.oidc_issuer_aliases,
    )
    return User(subject=identity.subject, roles=identity.roles, client=identity.client)


def hash_api_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def api_key_matches(key: str, stored_hash: str | None) -> bool:
    return stored_hash is not None and secrets.compare_digest(hash_api_key(key), stored_hash)


def new_api_key() -> str:
    """A workflow API key; only its hash and hint are stored, the key is shown once."""
    return f"wbk_live_{secrets.token_hex(16)}"


def api_key_hint(key: str) -> str:
    return f"{key[:12]}********"
