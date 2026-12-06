"""Siteverify rejects invalid tokens and responses from the wrong widget context."""

import secrets

import httpx
import pytest
from pydantic import SecretStr

from repody_common import turnstile


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        ({"success": True, "hostname": "example.test", "action": "contact"}, True),
        ({"success": True, "hostname": "other.test", "action": "contact"}, False),
        ({"success": True, "hostname": "example.test", "action": "signup"}, False),
        ({"success": False, "error-codes": ["timeout-or-duplicate"]}, False),
        ({"success": "true", "hostname": "example.test", "action": "contact"}, False),
        (None, False),
    ],
)
async def test_checks_siteverify_response(
    monkeypatch: pytest.MonkeyPatch, response: dict[str, object] | None, expected: bool
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == turnstile.SITEVERIFY
        assert b"remoteip=192.0.2.1" in request.content
        if response is None:
            return httpx.Response(503)
        return httpx.Response(200, json=response)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(turnstile.httpx, "AsyncClient", lambda **_: client)
    result = await turnstile.verify(
        "response-fixture",
        "192.0.2.1",
        secret=SecretStr(secrets.token_urlsafe(24)),
        hostname="example.test",
        action="contact",
    )
    assert result is expected


async def test_accepts_shared_httpx_client() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, json={"success": True}))
    )
    async with client:
        assert await turnstile.verify(
            "response-fixture",
            "192.0.2.1",
            secret=SecretStr(secrets.token_urlsafe(24)),
            client=client,
        )
