"""Tenant-scoped usage and audited platform-admin grants."""

from typing import Annotated

from fastapi import APIRouter, Header, Query
from pydantic import StringConstraints

from repody_core.api.deps import StoreDep, require
from repody_core.domain.identity import CoreUser
from repody_core.schemas.credits import CreditGrant, CreditGrantRequest, CreditUsage
from repody_core.schemas.errors import ForbiddenError

router = APIRouter(prefix="/credits", tags=["credits"])


@router.get("/usage")
async def get_credit_usage(
    store: StoreDep,
    user: Annotated[CoreUser, require("credits:read")],
    account_id: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CreditUsage:
    """List account balances and the extraction pages charged by Core."""
    if not user.is_platform_admin and account_id not in (None, user.account):
        raise ForbiddenError("Credits are scoped to your account.")
    return CreditUsage(
        accounts=await store.list_credit_usage(
            account_id=account_id if user.is_platform_admin else user.account,
            include_all=user.is_platform_admin and account_id is None,
            limit=limit,
            offset=offset,
        )
    )


@router.post(
    "/grants",
    status_code=201,
    responses={409: {"description": "The idempotency key belongs to a different grant."}},
    max_body_size=8192,  # NOSONAR(S930)
)
async def grant_credits(
    body: CreditGrantRequest,
    store: StoreDep,
    user: Annotated[CoreUser, require("credits:grant")],
    request_key: Annotated[
        str,
        Header(alias="Idempotency-Key"),
        StringConstraints(strip_whitespace=True, min_length=1, max_length=128),
    ],
) -> CreditGrant:
    """Grant credits and return the original receipt on a matching retry."""
    return await store.grant_credits(body, request_key=request_key, actor_sub=user.subject)
