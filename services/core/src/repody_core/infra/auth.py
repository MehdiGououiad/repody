"""Keycloak RS256 JWKS token verification adapter for ``repody_core``."""

from repody_common.keycloak import InvalidTokenError as InvalidTokenError
from repody_common.keycloak import verify_keycloak_identity
from repody_core.domain.identity import (
    CORE_PERMISSIONS as CORE_PERMISSIONS,
)
from repody_core.domain.identity import (
    DEV_USER as DEV_USER,
)
from repody_core.domain.identity import (
    CoreUser as CoreUser,
)
from repody_core.settings import get_settings


def user_from_token(token: str) -> CoreUser:
    """Verify a Keycloak access token and construct the service's domain caller."""
    settings = get_settings()
    identity = verify_keycloak_identity(
        token,
        issuer=settings.oidc_issuer,
        jwks_url=settings.oidc_jwks_url,
        audience=settings.oidc_audience,
        allowed_roles=CORE_PERMISSIONS.keys(),
        tenancy=settings.tenancy,
    )
    return CoreUser(
        subject=identity.subject,
        roles=identity.roles,
        client=identity.client,
        name=identity.name,
    )
