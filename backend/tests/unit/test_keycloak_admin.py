"""Smoke test that legacy backend's KeycloakAdmin wrapper binds settings cleanly.

Full KeycloakAdmin protocol tests live in ``packages/repody-common/tests/test_keycloak_admin.py``.
"""

import httpx
import pytest
from pydantic import SecretStr

from repody.infra.keycloak_admin import KeycloakAdmin, enabled
from repody.settings import get_settings

ISSUER = "http://keycloak:8080/realms/repody"


async def test_backend_wrapper_binds_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "keycloak_internal_issuer", ISSUER)
    monkeypatch.setattr(settings, "keycloak_admin_client_secret", SecretStr("s3cret"))
    assert enabled() is True

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 300})
        return httpx.Response(200, json=[])

    kc = KeycloakAdmin()
    kc._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        assert await kc.groups("client-") == []
    finally:
        await kc.close()
