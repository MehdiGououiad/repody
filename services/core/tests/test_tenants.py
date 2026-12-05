"""Tenant administration in Core with the real audit repository."""

import asyncio

from httpx import ASGITransport, AsyncClient

from repody_common.keycloak_admin import KcGroup, KcUser, KeycloakError
from repody_core.api.deps import optional_user
from repody_core.app.ports import CoreStore
from repody_core.infra.auth import CoreUser
from repody_core.main import create_app


class Directory:
    def __init__(self) -> None:
        self.groups: dict[str, KcGroup] = {}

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
        group = KcGroup(id="group-id", name=name)
        self.groups[name] = group
        return group

    async def members(self, group_id: str, *, roles: bool, first: int, limit: int) -> list[KcUser]:
        assert group_id == "group-id"
        assert not roles
        users = [KcUser("user-id", "member@example.test", "Member", "", True, 0, frozenset())]
        return users[first : first + limit]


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
