"""Public onboarding and platform administrator decisions."""

import hmac
from ipaddress import IPv6Address, IPv6Network, ip_address
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Query, Request, Response

from repody_common.turnstile import verify
from repody_core.api.deps import StoreDep
from repody_core.api.tenants import Admin, DirectoryDep
from repody_core.app import access
from repody_core.schemas.access import (
    AccessApproval,
    AccessRequestInput,
    AccessRequestView,
    AccessStatus,
    ApproveAccessRequest,
    DeclineAccessRequest,
)
from repody_core.settings import get_settings

router = APIRouter(tags=["access requests"])
RequestId = Annotated[str, Path(max_length=64)]


def _client_ip(request: Request, *, trust_cf: bool) -> str | None:
    address = request.headers.get("cf-connecting-ip") if trust_cf else None
    address = address or (request.client.host if request.client is not None else None)
    if address is None:
        return None
    try:
        parsed = ip_address(address)
    except ValueError:
        return None
    if isinstance(parsed, IPv6Address):
        return str(parsed.ipv4_mapped or parsed)
    return str(parsed)


@router.post(
    "/access-requests",
    status_code=202,
    # FastAPI limits the body before verifying the challenge.
    max_body_size=32 * 1024,  # NOSONAR(S930)
)
async def submit(body: AccessRequestInput, request: Request, store: StoreDep) -> None:
    """Accept the public contact form when access intake is enabled."""
    settings = get_settings()
    if not settings.access_requests_enabled:
        raise HTTPException(404, "Access intake is disabled.")
    ip = _client_ip(request, trust_cf=settings.access_request_trust_cf_ip)
    secret = settings.access_request_turnstile_secret
    if not await verify(
        body.turnstile_token,
        ip,
        secret=secret,
        hostname=settings.access_request_origin.host,
        action=settings.access_request_turnstile_action or None,
    ):
        raise HTTPException(400, "The anti-robot check failed; reload the page and try again.")
    # Group IPv6 privacy addresses from the same /64. The database stores only the digest.
    network = str(IPv6Network(f"{ip}/64", strict=False)) if ip and ":" in ip else ip or "unknown"
    key = secret.get_secret_value().encode() if secret else b"repody-local-access-requests"
    network_key = hmac.digest(key, network.encode(), "sha256").hex()
    retry_after = await store.submit_access_request(
        body, network_key=network_key, hourly_limit=settings.access_requests_per_hour
    )
    if retry_after is not None:
        raise HTTPException(
            429,
            "Too many requests from this network; try again later.",
            headers={"Retry-After": str(retry_after)},
        )


@router.get("/admin/requests")
async def list_requests(
    _admin: Admin,
    store: StoreDep,
    status: AccessStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[AccessRequestView]:
    """Read access requests for platform administrators."""
    return await store.list_access_requests(status=status, limit=limit, offset=offset)


@router.post("/admin/requests/{request_id}/approve")
async def approve(
    request_id: RequestId,
    body: ApproveAccessRequest,
    response: Response,
    user: Admin,
    directory: DirectoryDep,
    store: StoreDep,
) -> AccessApproval:
    """Approve the request and record the starting grant in Core."""
    response.headers["Cache-Control"] = "no-store"
    return await access.approve(store, directory, request_id, actor_sub=user.subject, decision=body)


@router.post("/admin/requests/{request_id}/decline")
async def decline(
    request_id: RequestId,
    body: DeclineAccessRequest,
    user: Admin,
    store: StoreDep,
) -> AccessRequestView:
    """Decline a request without provisioning a member."""
    return await store.decline_access_request(request_id, actor_sub=user.subject, note=body.note)
