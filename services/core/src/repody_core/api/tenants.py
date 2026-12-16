"""The tenant directory: platform administrators manage every tenant, a tenant's administrators
their own team."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response

from repody_core.api.deps import StoreDep, require
from repody_core.app import tenants
from repody_core.app.tenants import TenantDirectory
from repody_core.domain.errors import CoreError, NotFoundError
from repody_core.domain.identity import CoreUser
from repody_core.schemas.audit import AuditEventResponse
from repody_core.schemas.tenants import (
    Tenant,
    TenantMember,
    TenantMemberChange,
    TenantMemberCredential,
    TenantMemberInvite,
    TenantMemberPage,
    TenantPage,
)

router = APIRouter(prefix="/admin", tags=["tenant administration"])
Admin = Annotated[CoreUser, require("clients:manage")]
Account = Annotated[str, Path(pattern=r"^client-[a-z0-9][a-z0-9-]*$", max_length=64)]
MemberId = Annotated[str, Path(pattern=r"^[A-Za-z0-9:_-]{1,128}$")]


def _team_admin(account_id: Account, user: Annotated[CoreUser, require("team:manage")]) -> CoreUser:
    if not user.is_platform_admin and user.client != account_id:
        raise NotFoundError("Tenant not found.")
    return user


TeamAdmin = Annotated[CoreUser, Depends(_team_admin)]
Offset = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1, le=100)]


def get_directory(request: Request) -> TenantDirectory:
    directory = getattr(request.app.state, "tenant_directory", None)
    if directory is None:
        raise CoreError(503, "Tenant administration requires a Keycloak admin client.")
    return directory


DirectoryDep = Annotated[TenantDirectory, Depends(get_directory)]


@router.get("/tenants")
async def list_tenants(
    _admin: Admin, directory: DirectoryDep, offset: Offset = 0, limit: Limit = 50
) -> TenantPage:
    """List tenant groups in the configured identity realm."""
    return await tenants.list_tenants(directory, offset=offset, limit=limit)


@router.put("/tenants/{account_id}")
async def ensure_tenant(
    account_id: Account, user: Admin, directory: DirectoryDep, store: StoreDep
) -> Tenant:
    """Provision a tenant group if it does not already exist."""
    return await tenants.ensure_tenant(
        directory, store, account_id=account_id, actor_sub=user.subject
    )


@router.get("/tenants/{account_id}/members")
async def list_members(
    account_id: Account,
    _admin: TeamAdmin,
    directory: DirectoryDep,
    offset: Offset = 0,
    limit: Limit = 50,
) -> TenantMemberPage:
    """Read the members of a tenant group."""
    return await tenants.list_members(directory, account_id=account_id, offset=offset, limit=limit)


@router.post("/tenants/{account_id}/members", status_code=201)
async def invite_member(
    account_id: Account,
    body: TenantMemberInvite,
    response: Response,
    user: TeamAdmin,
    directory: DirectoryDep,
    store: StoreDep,
) -> TenantMemberCredential:
    """Invite a tenant member with a temporary credential."""
    response.headers["Cache-Control"] = "no-store"
    return await tenants.invite_member(
        directory, store, account_id=account_id, actor_sub=user.subject, request=body
    )


@router.patch("/tenants/{account_id}/members/{user_id}")
async def change_member(
    account_id: Account,
    user_id: MemberId,
    body: TenantMemberChange,
    user: TeamAdmin,
    directory: DirectoryDep,
    store: StoreDep,
) -> TenantMember:
    """Set a tenant member's application role or enabled state."""
    return await tenants.change_member(
        directory,
        store,
        account_id=account_id,
        user_id=user_id,
        actor_sub=user.subject,
        request=body,
    )


@router.post("/tenants/{account_id}/members/{user_id}/password")
async def reset_member_password(
    account_id: Account,
    user_id: MemberId,
    response: Response,
    user: TeamAdmin,
    directory: DirectoryDep,
    store: StoreDep,
) -> TenantMemberCredential:
    """Rotate a tenant member's temporary credential and end their Keycloak sessions."""
    response.headers["Cache-Control"] = "no-store"
    return await tenants.reset_member_password(
        directory, store, account_id=account_id, user_id=user_id, actor_sub=user.subject
    )


@router.delete("/tenants/{account_id}/members/{user_id}", status_code=204)
async def remove_member(
    account_id: Account,
    user_id: MemberId,
    user: TeamAdmin,
    directory: DirectoryDep,
    store: StoreDep,
) -> None:
    """Disable a tenant member, end their Keycloak sessions, and remove their membership."""
    await tenants.remove_member(
        directory, store, account_id=account_id, user_id=user_id, actor_sub=user.subject
    )


@router.get("/events")
async def list_events(
    _admin: Admin,
    store: StoreDep,
    account_id: Annotated[str | None, Query(max_length=64)] = None,
    limit: Limit = 50,
) -> list[AuditEventResponse]:
    """Read the latest provisioning, onboarding, and grant events."""
    return await store.list_audit_events(account_id=account_id, limit=limit, administrative=True)
