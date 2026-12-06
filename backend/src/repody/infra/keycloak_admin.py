"""Keycloak's Admin REST API bound to legacy backend settings.

Delegates implementation to ``repody_common.keycloak_admin.KeycloakAdmin``.
"""

from functools import cache

from pydantic import SecretStr
from repody_common.keycloak_admin import KcGroup as KcGroup
from repody_common.keycloak_admin import KcUser as KcUser
from repody_common.keycloak_admin import KeycloakAdmin as _BaseKeycloakAdmin
from repody_common.keycloak_admin import KeycloakError as KeycloakError

from repody.settings import get_settings


def enabled() -> bool:
    return bool(get_settings().keycloak_admin_client_secret)


class KeycloakAdmin(_BaseKeycloakAdmin):
    def __init__(self) -> None:
        settings = get_settings()
        issuer = (settings.keycloak_internal_issuer or settings.oidc_issuer or "").rstrip("/")
        secret = settings.keycloak_admin_client_secret or SecretStr("")
        super().__init__(
            issuer,
            client_id=settings.keycloak_admin_client_id,
            client_secret=secret,
        )


@cache
def keycloak_admin() -> KeycloakAdmin:
    return KeycloakAdmin()
