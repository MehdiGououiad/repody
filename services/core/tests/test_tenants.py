"""Tenant administration in Core with the real audit repository."""

import asyncio
from dataclasses import replace

from httpx import ASGITransport, AsyncClient

from repody_common.keycloak_admin import KcGroup, KcUser, KeycloakError
from repody_core.api.deps import optional_user
from repody_core.app.ports import CoreStore
from repody_core.infra.auth import CoreUser
from repody_core.main import create_app


class Directory:
    def __init__(self) -> None:
        self.groups: dict[str, KcGroup] = {}
        self.users: dict[str, KcUser] = {}
        self.memberships: dict[str, set[KcGroup]] = {}
        self.logout_calls: list[str] = []
        self.refuse_password = False

    async def group_page(
        self, prefix: str, *, first: int, limit: int
    ) -> tuple[list[KcGroup], int | None]:
        page = [g for g in self.groups.values() if g.name.startswith(prefix)][first : first + limit]
        return page, first + limit if len(page) == limit else None

    async def group(self, name: str) -> KcGroup | None:
        return self.groups.get(name)

    async def create_group(self, name: str) -> KcGroup:
        await asyncio.sleep(0)
        if name in self.groups:
            raise KeycloakError(409, "It already exists in Keycloak.")
        group = KcGroup(id=f"group-{name}", name=name)
        self.groups[name] = group
        return group

    async def members(self, group_id: str, *, roles: bool, first: int, limit: int) -> list[KcUser]:
        assert roles
        users = [
            user
            for user in self.users.values()
            if any(group.id == group_id for group in self.memberships[user.id])
        ]
        return users[first : first + limit]

    async def user(self, user_id: str) -> KcUser:
        return self.users[user_id]

    async def user_groups(self, user_id: str) -> list[KcGroup]:
        return list(self.memberships.get(user_id, ()))

    async def create_user(
        self, *, email: str, first_name: str, last_name: str, tenant: KcGroup
    ) -> str:
        if any(user.email == email for user in self.users.values()):
            raise KeycloakError(409, "User exists.")
        user_id = f"user-{len(self.users) + 1}"
        self.users[user_id] = KcUser(user_id, email, first_name, last_name, False, 0, frozenset())
        self.memberships[user_id] = {tenant}
        return user_id

    async def set_role(self, user_id: str, role: str, managed: frozenset[str]) -> None:
        prior = self.users[user_id]
        self.users[user_id] = replace(prior, realm_roles=(prior.realm_roles - managed) | {role})

    async def set_temporary_password(self, _user_id: str, password: str) -> None:
        if self.refuse_password:
            raise KeycloakError(502, "Credential setup failed.")
        assert len(password) >= 24

    async def set_enabled(self, user_id: str, enabled: bool) -> None:
        self.users[user_id] = replace(self.users[user_id], enabled=enabled)

    async def logout(self, user_id: str) -> None:
        self.logout_calls.append(user_id)

    async def leave(self, user_id: str, group_id: str) -> None:
        await asyncio.sleep(0)
        self.memberships[user_id] = {g for g in self.memberships[user_id] if g.id != group_id}


async def test_platform_admin_provisions_tenants_through_core(core_store: CoreStore) -> None:
    app = create_app()
    current: CoreUser | None = None
    app.dependency_overrides[optional_user] = lambda: current
    path = "/v1/admin/tenants"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(path)).status_code == 401
        current = CoreUser("tenant-admin", frozenset({"admin"}), client="client-atlas")
        assert (await client.put(f"{path}/client-atlas")).status_code == 403
        current = CoreUser("platform-admin", frozenset({"platform_admin"}))
        assert (await client.get(path)).status_code == 503
        app.state.tenant_directory = directory = Directory()
        assert (await client.put(f"{path}/realm-admins")).status_code == 422
        assert (await client.get(f"{path}/client-missing/members")).status_code == 404
        first, second = await asyncio.gather(
            client.put(f"{path}/client-atlas"),
            client.put(f"{path}/client-atlas"),
        )
        assert first.status_code == second.status_code == 200
        assert first.json() == second.json() == {"account_id": "client-atlas"}
        assert list(directory.groups) == ["client-atlas"]
        assert (await client.get(path, params={"limit": 1})).json() == {
            "tenants": [{"account_id": "client-atlas"}],
            "next_offset": 1,
        }
        await directory.create_user(
            email="member@example.test",
            first_name="Member",
            last_name="",
            tenant=directory.groups["client-atlas"],
        )
        members = await client.get(f"{path}/client-atlas/members")
        assert members.status_code == 200
        assert members.json()["members"][0]["email"] == "member@example.test"
        assert (await client.get(f"{path}/client-atlas/members", params={"offset": 1})).json() == {
            "members": [],
            "next_offset": None,
        }

    events = await core_store.list_audit_events(account_id="client-atlas")
    assert len(events) == 2
    assert {event.detail["created"] for event in events} == {False, True}
    assert {event.action for event in events} == {"tenant.provisioned"}
    assert {event.actor_sub for event in events} == {"platform-admin"}


async def test_member_administration_stays_scoped_and_audited(core_store: CoreStore) -> None:
    app = create_app()
    app.dependency_overrides[optional_user] = lambda: CoreUser(
        "platform-admin", frozenset({"platform_admin"})
    )
    app.state.tenant_directory = directory = Directory()
    atlas = await directory.create_group("client-atlas")
    other = await directory.create_group("client-other")
    path = "/v1/admin/tenants/client-atlas/members"
    invite = {"email": "member@example.test", "role": "operator"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (
            await client.post(path, json=invite | {"role": "platform_admin"})
        ).status_code == 422
        directory.refuse_password = True
        assert (await client.post(path, json=invite)).status_code == 502
        directory.refuse_password = False
        [pending] = (await client.get(path)).json()["members"]
        assert not pending["enabled"]
        assert (await client.post(path, json=invite)).status_code == 409

        invitation = await client.post(path, json=invite | {"email": "second@example.test"})
        assert invitation.status_code == 201
        assert invitation.headers["Cache-Control"] == "no-store"
        assert invitation.json()["user"]["enabled"] is True
        user_id = invitation.json()["user"]["id"]
        target = f"{path}/{user_id}"
        other_target = target.replace(atlas.name, other.name)
        assert (await client.delete(other_target)).status_code == 404
        directory.memberships[user_id].add(other)
        assert (await client.delete(target)).status_code == 409
        directory.memberships[user_id].remove(other)
        user = directory.users[user_id]
        directory.users[user_id] = replace(user, realm_roles=frozenset({"platform_admin"}))
        assert (await client.post(f"{target}/password")).status_code == 403
        directory.users[user_id] = replace(user, service_account=True)
        assert (await client.delete(target)).status_code == 403
        directory.users[user_id] = user
        assert (await client.patch(target, json={})).status_code == 422
        updated = await client.patch(target, json={"role": "viewer", "enabled": False})
        assert updated.json()["role"] == "viewer"
        assert updated.json()["enabled"] is False
        reset = await client.post(f"{target}/password")
        assert reset.status_code == 200
        assert reset.headers["Cache-Control"] == "no-store"
        removed = await client.delete(target)
        assert removed.status_code == 204
        assert directory.logout_calls == [user_id] * 3
        assert (await client.patch(target, json={"enabled": True})).status_code == 404
        assert (await client.get(path)).json()["members"] == [pending]

    events = await core_store.list_audit_events(account_id=atlas.name)
    assert [event.action for event in events] == [
        "tenant.member.invited",
        "tenant.member.updated",
        "tenant.member.password_reset",
        "tenant.member.removed",
    ]
    assert [event.detail for event in events] == [
        {"role": "operator"},
        {"role": "viewer", "enabled": False},
        {},
        {},
    ]
    assert {event.resource_id for event in events} == {user_id}
