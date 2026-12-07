"""Validate Cloudflare Turnstile responses through Siteverify."""

import httpx
import structlog
from pydantic import SecretStr

log = structlog.get_logger(__name__)
SITEVERIFY = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


async def verify(
    token: str,
    ip: str | None,
    *,
    secret: SecretStr | None,
    hostname: str | None = None,
    action: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> bool:
    if secret is None or not secret.get_secret_value():
        return True
    if not token or len(token) > 2048:
        return False
    data = {"secret": secret.get_secret_value(), "response": token}
    if ip is not None:
        data["remoteip"] = ip
    try:
        if client is not None:
            response = await client.post(SITEVERIFY, data=data)
            response.raise_for_status()
            result = response.json()
        else:
            async with httpx.AsyncClient(timeout=10) as local_client:
                response = await local_client.post(SITEVERIFY, data=data)
                response.raise_for_status()
                result = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("turnstile_verify_failed", error=type(exc).__name__)
        return False
    return (
        isinstance(result, dict)
        and result.get("success") is True
        and (hostname is None or result.get("hostname") == hostname)
        and (action is None or result.get("action") == action)
    )
