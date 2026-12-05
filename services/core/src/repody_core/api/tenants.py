"""Platform administrator routes for the tenant directory."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request

from repody_core.api.deps import StoreDep, require
from repody_core.app import tenants
from repody_core.app.tenants import TenantDirectory
from repody_core.infra.auth import CoreUser
from repody_core.schemas.errors import CoreError
from repody_core.schemas.tenants import Tenant, TenantMemberPage, TenantPage

router = APIRouter(prefix="/admin/tenants", tags=["tenant administration"])
Admin = Annotated[CoreUser, require("clients:manage")]
Account = Annotated[str, Path(pattern=r"^client-[a-z0-9][a-z0-9-]*$", max_length=64)]
Offset = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1, le=100)]


def get_directory(request: Request) -> TenantDirectory:
    directory = getattr(request.app.state, "tenant_directory", None)
    if directory is None:
        raise CoreError(503, "Tenant administration requires a Keycloak admin client.")
    return directory


DirectoryDep = Annotated[TenantDirectory, Depends(get_directory)]


@router.get("")
async def list_tenants(
    _admin: Admin, directory: DirectoryDep, offset: Offset = 0, limit: Limit = 50
) -> TenantPage:
    """List tenant groups in the configured identity realm."""
    return await tenants.list_tenants(directory, offset=offset, limit=limit)


@router.put("/{account_id}")
async def ensure_tenant(
    account_id: Account, user: Admin, directory: DirectoryDep, store: StoreDep
) -> Tenant:
    """Provision a tenant group if it does not already exist."""
    return await tenants.ensure_tenant(
        directory, store, account_id=account_id, actor_sub=user.subject
    )


@router.get("/{account_id}/members")
async def list_members(
    account_id: Account,
    _admin: Admin,
    directory: DirectoryDep,
    offset: Offset = 0,
    limit: Limit = 50,
) -> TenantMemberPage:
    """Read the members of a tenant group."""
    return await tenants.list_members(directory, account_id=account_id, offset=offset, limit=limit)
