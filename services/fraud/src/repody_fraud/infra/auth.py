"""Caller identity and RBAC for ``repody_fraud`` (Keycloak RS256 JWKS)."""

from dataclasses import dataclass

from repody_common.keycloak import InvalidTokenError as InvalidTokenError
from repody_common.keycloak import verify_keycloak_identity
from repody_fraud.settings import get_settings

PERM_READ = "fraud:read"
PERM_WRITE = "fraud:write"

FRAUD_PERMISSIONS: dict[str, frozenset[str]] = {
    "viewer": frozenset({PERM_READ}),
    "operator": frozenset({PERM_READ, PERM_WRITE}),
    "checker": frozenset({PERM_READ}),
    "admin": frozenset({PERM_READ, PERM_WRITE}),
    "platform_admin": frozenset({PERM_READ, PERM_WRITE}),
}


@dataclass(frozen=True, slots=True)
class FraudUser:
    """Authenticated caller identity."""

    subject: str
    roles: frozenset[str]
    client: str | None = None

    def can(self, permission: str) -> bool:
        return any(permission in FRAUD_PERMISSIONS.get(role, ()) for role in self.roles)

    @property
    def account(self) -> str | None:
        if "platform_admin" in self.roles:
            return None
        return self.client


DEV_USER = FraudUser(subject="dev-local", roles=frozenset({"platform_admin"}))


def user_from_token(token: str) -> FraudUser:
    """Verify a Keycloak access token and construct the service's caller."""
    settings = get_settings()
    identity = verify_keycloak_identity(
        token,
        issuer=settings.oidc_issuer,
        jwks_url=settings.oidc_jwks_url,
        audience=settings.oidc_audience,
        allowed_roles=FRAUD_PERMISSIONS.keys(),
        require_client_group=settings.require_client_group,
    )
    return FraudUser(subject=identity.subject, roles=identity.roles, client=identity.client)
