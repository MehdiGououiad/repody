"""Configure the shared Turnstile verifier for legacy access intake."""

from repody_common.turnstile import verify as siteverify

from repody.settings import get_settings


async def verify(token: str, ip: str | None) -> bool:
    return await siteverify(token, ip, secret=get_settings().turnstile_secret)
