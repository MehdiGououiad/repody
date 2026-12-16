"""Manage tenant groups and memberships in Core's identity directory."""

import secrets
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Protocol

from repody_common.keycloak import CLIENT_GROUP_PREFIX
from repody_common.keycloak_admin import KcGroup, KcUser, KeycloakError
from repody_common.tenant_identity import CLIENT_ROLES
from repody_core.app.ports import CoreStore
from repody_core.domain.errors import ConflictError, ForbiddenError, NotFoundError
from repody_core.schemas.tenants import (
    Tenant,
    TenantMember,
    TenantMemberChange,
    TenantMemberCredential,
    TenantMemberInvite,
    TenantMemberPage,
    TenantPage,
)

MANAGED_ROLES = frozenset(CLIENT_ROLES)


class TenantDirectory(Protocol):
    async def group_page(
        self, prefix: str, *, first: int, limit: int
    ) -> tuple[list[KcGroup], int | None]: ...

    async def group(self, name: str) -> KcGroup | None: ...

    async def create_group(self, name: str) -> KcGroup: ...

    async def members(
        self, group_id: str, *, roles: bool, first: int, limit: int
    ) -> list[KcUser]: ...

    async def user(self, user_id: str) -> KcUser: ...

    async def find_user(self, email: str) -> KcUser | None: ...

    async def user_groups(self, user_id: str) -> list[KcGroup]: ...

    async def create_user(
        self, *, email: str, first_name: str, last_name: str, tenant: KcGroup
    ) -> str: ...

    async def set_temporary_password(self, user_id: str, password: str) -> None: ...

    async def set_role(self, user_id: str, role: str, managed: frozenset[str]) -> None: ...

    async def set_enabled(self, user_id: str, enabled: bool) -> None: ...

    async def logout(self, user_id: str) -> None: ...

    async def leave(self, user_id: str, group_id: str) -> None: ...


async def list_tenants(directory: TenantDirectory, *, offset: int, limit: int) -> TenantPage:
    groups, next_offset = await directory.group_page(CLIENT_GROUP_PREFIX, first=offset, limit=limit)
    return TenantPage(
        tenants=[Tenant(account_id=group.name) for group in groups],
        next_offset=next_offset,
    )


async def ensure_tenant(
    directory: TenantDirectory, store: CoreStore, *, account_id: str, actor_sub: str
) -> Tenant:
    group, created = await ensure_group(directory, account_id)
    await store.audit_tenant_provisioning(
        actor_sub=actor_sub, account_id=group.name, group_id=group.id, created=created
    )
    return Tenant(account_id=group.name)


async def ensure_group(directory: TenantDirectory, account_id: str) -> tuple[KcGroup, bool]:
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
    return group, created


async def list_members(
    directory: TenantDirectory, *, account_id: str, offset: int, limit: int
) -> TenantMemberPage:
    group = await _tenant_group(directory, account_id)
    users = await directory.members(group.id, roles=True, first=offset, limit=limit)
    return TenantMemberPage(
        members=[_member_view(user) for user in users],
        next_offset=offset + limit if len(users) == limit else None,
    )


async def _tenant_group(directory: TenantDirectory, account_id: str) -> KcGroup:
    group = await directory.group(account_id)
    if group is None:
        raise NotFoundError("Tenant not found.")
    return group


def _member_view(user: KcUser) -> TenantMember:
    return TenantMember(
        id=user.id,
        email=user.email,
        first_name=user.first_name,
        last_name=user.last_name,
        enabled=user.enabled,
        created_at=datetime.fromtimestamp(user.created_ms / 1000, UTC) if user.created_ms else None,
        role=next((role for role in reversed(CLIENT_ROLES) if role in user.realm_roles), None),
    )


@asynccontextmanager
async def member_lease(store: CoreStore, user_id: str) -> AsyncGenerator[None]:
    """Serialize Keycloak mutations for one member using a committed short DB lease."""
    lease_token = await store.acquire_tenant_member_lease(user_id)
    try:
        yield
    finally:
        await store.release_tenant_member_lease(user_id, lease_token=lease_token)


def _refuse_own_access(user_id: str, actor_sub: str) -> None:
    """An administrator who demotes or removes themselves may leave the team without one."""
    if user_id == actor_sub:
        raise ForbiddenError("Another administrator must change your own access.")


async def verify_managed_member(directory: TenantDirectory, group: KcGroup, user_id: str) -> KcUser:
    tenant_ids = {
        membership.id
        for membership in await directory.user_groups(user_id)
        if membership.name.casefold().startswith(CLIENT_GROUP_PREFIX)
    }
    if group.id not in tenant_ids:
        raise NotFoundError("Member not found in this tenant.")
    if tenant_ids != {group.id}:
        raise ConflictError(
            "This member belongs to multiple tenants. Resolve membership in Keycloak."
        )
    user = await directory.user(user_id)
    if user.service_account or "platform_admin" in user.realm_roles:
        raise ForbiddenError("Manage privileged identities in Keycloak.")
    return user


async def invite_member(
    directory: TenantDirectory,
    store: CoreStore,
    *,
    account_id: str,
    actor_sub: str,
    request: TenantMemberInvite,
) -> TenantMemberCredential:
    group = await _tenant_group(directory, account_id)
    credential = await invite_identity(directory, store, group, request)
    await store.audit_tenant_member_change(
        actor_sub=actor_sub,
        account_id=account_id,
        user_id=credential.user.id,
        action="tenant.member.invited",
        detail={"role": request.role},
    )
    return credential


async def invite_identity(
    directory: TenantDirectory, store: CoreStore, group: KcGroup, request: TenantMemberInvite
) -> TenantMemberCredential:
    user_id = await directory.create_user(
        email=request.email,
        first_name=request.first_name,
        last_name=request.last_name,
        tenant=group,
    )
    async with member_lease(store, user_id):
        await verify_managed_member(directory, group, user_id)
        password = secrets.token_urlsafe(24)
        await directory.set_role(user_id, request.role, MANAGED_ROLES)
        await directory.set_temporary_password(user_id, password)
        await directory.set_enabled(user_id, True)
        user = await directory.user(user_id)
    return TenantMemberCredential(user=_member_view(user), temporary_password=password)


async def change_member(
    directory: TenantDirectory,
    store: CoreStore,
    *,
    account_id: str,
    user_id: str,
    actor_sub: str,
    request: TenantMemberChange,
) -> TenantMember:
    _refuse_own_access(user_id, actor_sub)
    group = await _tenant_group(directory, account_id)
    async with member_lease(store, user_id):
        await verify_managed_member(directory, group, user_id)
        if request.enabled is False:
            await directory.set_enabled(user_id, False)
        if request.role is not None:
            await directory.set_role(user_id, request.role, MANAGED_ROLES)
        if request.enabled is False or request.role is not None:
            await directory.logout(user_id)
        if request.enabled is True:
            await directory.set_enabled(user_id, True)
        user = await directory.user(user_id)
    detail: dict[str, str | bool] = {}
    if request.role is not None:
        detail["role"] = request.role
    if request.enabled is not None:
        detail["enabled"] = request.enabled
    await store.audit_tenant_member_change(
        actor_sub=actor_sub,
        account_id=account_id,
        user_id=user_id,
        action="tenant.member.updated",
        detail=detail,
    )
    return _member_view(user)


async def reset_member_password(
    directory: TenantDirectory, store: CoreStore, *, account_id: str, user_id: str, actor_sub: str
) -> TenantMemberCredential:
    _refuse_own_access(user_id, actor_sub)
    group = await _tenant_group(directory, account_id)
    async with member_lease(store, user_id):
        user = await verify_managed_member(directory, group, user_id)
        password = secrets.token_urlsafe(24)
        await directory.set_temporary_password(user_id, password)
        await directory.logout(user_id)
    await store.audit_tenant_member_change(
        actor_sub=actor_sub,
        account_id=account_id,
        user_id=user_id,
        action="tenant.member.password_reset",
        detail={},
    )
    return TenantMemberCredential(user=_member_view(user), temporary_password=password)


async def remove_member(
    directory: TenantDirectory, store: CoreStore, *, account_id: str, user_id: str, actor_sub: str
) -> None:
    _refuse_own_access(user_id, actor_sub)
    group = await _tenant_group(directory, account_id)
    async with member_lease(store, user_id):
        await verify_managed_member(directory, group, user_id)
        await directory.set_enabled(user_id, False)
        await directory.logout(user_id)
        await directory.leave(user_id, group.id)
    await store.audit_tenant_member_change(
        actor_sub=actor_sub,
        account_id=account_id,
        user_id=user_id,
        action="tenant.member.removed",
        detail={},
    )
