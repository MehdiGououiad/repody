"""Provision the Keycloak groups that define tenant scope in Core."""

from datetime import UTC, datetime
from typing import Protocol

from repody_common.keycloak import CLIENT_GROUP_PREFIX
from repody_common.keycloak_admin import KcGroup, KcUser, KeycloakError
from repody_core.app.ports import CoreStore
from repody_core.schemas.errors import NotFoundError
from repody_core.schemas.tenants import Tenant, TenantMember, TenantMemberPage, TenantPage


class TenantDirectory(Protocol):
    async def group_page(
        self, prefix: str, *, first: int, limit: int
    ) -> tuple[list[KcGroup], int | None]: ...

    async def group(self, name: str) -> KcGroup | None: ...

    async def create_group(self, name: str) -> KcGroup: ...

    async def members(
        self, group_id: str, *, roles: bool, first: int, limit: int
    ) -> list[KcUser]: ...


async def list_tenants(directory: TenantDirectory, *, offset: int, limit: int) -> TenantPage:
    groups, next_offset = await directory.group_page(CLIENT_GROUP_PREFIX, first=offset, limit=limit)
    return TenantPage(
        tenants=[Tenant(account_id=group.name) for group in groups],
        next_offset=next_offset,
    )


async def ensure_tenant(
    directory: TenantDirectory, store: CoreStore, *, account_id: str, actor_sub: str
) -> Tenant:
    group = await directory.group(account_id)
    created = False
    if group is None:
        try:
            group = await directory.create_group(account_id)
            created = True
        except KeycloakError as exc:
            # Two API instances may try to provision the same Keycloak group.
            if exc.status != 409 or (group := await directory.group(account_id)) is None:
                raise
    # The event records the request, including a retry after Keycloak succeeded
    # but Core could not commit its audit entry.
    await store.audit_tenant_provisioning(
        actor_sub=actor_sub, account_id=group.name, group_id=group.id, created=created
    )
    return Tenant(account_id=group.name)


async def list_members(
    directory: TenantDirectory, *, account_id: str, offset: int, limit: int
) -> TenantMemberPage:
    group = await directory.group(account_id)
    if group is None:
        raise NotFoundError("Tenant not found.")
    users = await directory.members(group.id, roles=False, first=offset, limit=limit)
    return TenantMemberPage(
        members=[
            TenantMember(
                id=user.id,
                email=user.email,
                first_name=user.first_name,
                last_name=user.last_name,
                enabled=user.enabled,
                created_at=datetime.fromtimestamp(user.created_ms / 1000, UTC)
                if user.created_ms
                else None,
            )
            for user in users
        ],
        next_offset=offset + limit if len(users) == limit else None,
    )
