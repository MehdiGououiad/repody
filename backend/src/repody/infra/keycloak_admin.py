"""Configure the shared Keycloak Admin REST client for legacy IDP."""

from functools import cache

from pydantic import SecretStr
from repody_common.keycloak_admin import KcGroup as KcGroup
from repody_common.keycloak_admin import KcUser as KcUser
from repody_common.keycloak_admin import KeycloakAdmin as KeycloakAdmin
from repody_common.keycloak_admin import KeycloakError as KeycloakError

from repody.settings import get_settings


def enabled() -> bool:
    return bool(get_settings().keycloak_admin_client_secret)


@cache
def keycloak_admin() -> KeycloakAdmin:
    settings = get_settings()
    return KeycloakAdmin(
        settings.keycloak_internal_issuer or settings.oidc_issuer or "",
        client_id=settings.keycloak_admin_client_id,
        client_secret=settings.keycloak_admin_client_secret or SecretStr(""),
    )
