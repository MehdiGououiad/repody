"""Caller identity and RBAC for ``repody_core`` (Keycloak RS256 JWKS)."""

from dataclasses import dataclass

from repody_common.keycloak import InvalidTokenError as InvalidTokenError
from repody_common.keycloak import verify_keycloak_identity
from repody_core.settings import get_settings

_CREDITS_READ = "credits:read"

CORE_PERMISSIONS: dict[str, frozenset[str]] = {
    "viewer": frozenset({"case:read", "approval:read", "audit:read"}),
    "operator": frozenset(
        {
            "case:read",
            "case:write",
            _CREDITS_READ,
            "approval:read",
            "approval:make",
            "audit:read",
        }
    ),
    "checker": frozenset(
        {
            "case:read",
            "approval:read",
            "approval:check",
            "audit:read",
        }
    ),
    "admin": frozenset(
        {
            "case:read",
            "case:write",
            "workflow:delete",
            _CREDITS_READ,
            "approval:read",
            "approval:make",
            "approval:check",
            "audit:read",
        }
    ),
    "platform_admin": frozenset(
        {
            "case:read",
            "case:write",
            "workflow:delete",
            _CREDITS_READ,
            "approval:read",
            "approval:make",
            "approval:check",
            "audit:read",
            "audit:verify",
            "credits:grant",
            "clients:manage",
        }
    ),
}


@dataclass(frozen=True, slots=True)
class CoreUser:
    """Authenticated caller identity."""

    subject: str
    roles: frozenset[str]
    client: str | None = None

    def can(self, permission: str) -> bool:
        """Whether any of the caller's roles grants ``permission``."""
        return any(permission in CORE_PERMISSIONS.get(role, ()) for role in self.roles)

    @property
    def is_platform_admin(self) -> bool:
        """Whether the caller holds platform-wide administrative scope."""
        return "platform_admin" in self.roles

    @property
    def account(self) -> str | None:
        """Tenant account scope (None for platform admins)."""
        if self.is_platform_admin:
            return None
        return self.client


DEV_USER = CoreUser(subject="dev-local", roles=frozenset({"platform_admin"}))


def user_from_token(token: str) -> CoreUser:
    """Verify a Keycloak access token and construct the service's caller."""
    settings = get_settings()
    identity = verify_keycloak_identity(
        token,
        issuer=settings.oidc_issuer,
        jwks_url=settings.oidc_jwks_url,
        audience=settings.oidc_audience,
        allowed_roles=CORE_PERMISSIONS.keys(),
        tenancy=settings.tenancy,
    )
    return CoreUser(subject=identity.subject, roles=identity.roles, client=identity.client)
