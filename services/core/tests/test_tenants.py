"""Tenant administration in Core with the real audit repository."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from hatchet_sdk import Context
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.keycloak_admin import KcGroup, KcUser, KeycloakError
from repody_core.api.deps import optional_user
from repody_core.app.ports import CoreStore
from repody_core.infra.auth import CoreUser
from repody_core.infra.models import AccessRequest, AccessRequestWindow
from repody_core.main import create_app
from repody_core.settings import get_settings
from repody_core.worker import prune_access_requests

TASK_CONTEXT = MagicMock(spec=Context)  # the tasks under test never read it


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

    async def find_user(self, email: str) -> KcUser | None:
        return next((user for user in self.users.values() if user.email == email), None)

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


async def test_a_company_administrator_manages_their_own_team(core_store: CoreStore) -> None:
    app = create_app()
    current = CoreUser("platform-admin", frozenset({"platform_admin"}))
    app.dependency_overrides[optional_user] = lambda: current
    app.state.tenant_directory = directory = Directory()
    for account in ("client-atlas", "client-other"):
        await directory.create_group(account)
    tenants = "/v1/admin/tenants"
    team = f"{tenants}/client-atlas/members"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:

        async def invite(path: str, email: str, role: str) -> str:
            answer = await client.post(path, json={"email": email, "role": role})
            assert answer.status_code == 201
            return answer.json()["user"]["id"]

        chief = await invite(team, "chief@example.test", "admin")
        stranger = await invite(f"{tenants}/client-other/members", "x@example.test", "operator")

        current = CoreUser(chief, frozenset({"admin"}), client="client-atlas")
        actor = (await client.get("/v1/platform/me")).json()
        assert actor["account_id"] == "client-atlas"
        assert "team:manage" in actor["permissions"]
        colleague = await invite(team, "colleague@example.test", "operator")
        changed = await client.patch(f"{team}/{colleague}", json={"role": "checker"})
        assert changed.json()["role"] == "checker"
        assert (await client.post(f"{team}/{colleague}/password")).status_code == 200

        # Another company's team, and what only Repody manages.
        other = f"{tenants}/client-other/members"
        assert (await client.get(other)).status_code == 404
        assert (await client.delete(f"{other}/{stranger}")).status_code == 404
        assert (await client.delete(f"{team}/{stranger}")).status_code == 404
        assert (await client.get(tenants)).status_code == 403

        # Their own access: another administrator changes it.
        assert (await client.patch(f"{team}/{chief}", json={"role": "viewer"})).status_code == 403
        assert (await client.delete(f"{team}/{chief}")).status_code == 403
        assert (await client.post(f"{team}/{chief}/password")).status_code == 403

        current = CoreUser(colleague, frozenset({"checker"}), client="client-atlas")
        assert (await client.get(team)).status_code == 403


async def test_people_are_named_to_their_own_company(core_store: CoreStore) -> None:
    app = create_app()
    current = CoreUser("nobody", frozenset())
    app.dependency_overrides[optional_user] = lambda: current

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:

        async def sign_in(subject: str, role: str, company: str | None, name: str) -> list[str]:
            nonlocal current
            current = CoreUser(subject, frozenset({role}), client=company, name=name)
            assert (await client.get("/v1/platform/me")).status_code == 200
            return [person["name"] for person in (await client.get("/v1/platform/people")).json()]

        assert await sign_in("u1", "operator", "client-a", "Ana Old") == ["Ana Old"]
        assert await sign_in("u1", "operator", "client-a", "Ana") == ["Ana"]
        assert await sign_in("u2", "viewer", "client-a", "Bob") == ["Ana", "Bob"]
        assert await sign_in("u1", "operator", "client-b", "Ana") == ["Ana"]  # changed company
        assert await sign_in("u3", "platform_admin", None, "Rita") == ["Ana", "Ana", "Bob", "Rita"]


async def test_core_accepts_and_decides_access_requests(
    core_store: CoreStore, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "access_requests_enabled", True)
    monkeypatch.setattr(settings, "access_requests_per_hour", 2)
    app = create_app()
    app.state.tenant_directory = directory = Directory()
    current: CoreUser | None = None
    app.dependency_overrides[optional_user] = lambda: current
    body = {
        "name": "First Applicant",
        "email": "applicant@example.test",
        "company": "Atlas",
        "consent": True,
        "message": "Hello.",
    }
    path = "/v1/access-requests"
    admin = "/v1/admin/requests"
    origin = str(settings.access_request_origin).rstrip("/")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        preflight = await client.options(
            path,
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type",
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers["Access-Control-Allow-Origin"] == origin
        assert (await client.get(admin)).status_code == 401
        current = CoreUser("tenant-admin", frozenset({"admin"}), client="client-atlas")
        assert (await client.get(admin)).status_code == 403
        assert (await client.post(path, json=body | {"consent": False})).status_code == 422
        responses = await asyncio.gather(*(client.post(path, json=body) for _ in range(3)))
        assert sorted(response.status_code for response in responses) == [202, 202, 429]
        limited = next(response for response in responses if response.status_code == 429)
        assert int(limited.headers["Retry-After"]) > 0
        # Core must not accept an attacker-supplied client IP unless configured for Cloudflare.
        spoof = await client.post(path, json=body, headers={"CF-Connecting-IP": "192.0.2.7"})
        assert spoof.status_code == 429
        current = CoreUser("platform-admin", frozenset({"platform_admin"}))
        [pending] = (await client.get(admin, params={"status": "new"})).json()
        assert pending["message"] == "Hello.\n\nHello."
        assert "network_key" not in pending
        approve = f"{admin}/{pending['id']}/approve"
        outcomes = await asyncio.gather(
            *(client.post(approve, json={"slug": "atlas", "credits": 14}) for _ in range(2))
        )
        assert sorted(response.status_code for response in outcomes) == [200, 409]
        approved = next(response for response in outcomes if response.status_code == 200)
        assert approved.headers["Cache-Control"] == "no-store"
        assert approved.json()["request"]["status"] == "approved"
        assert approved.json()["invited"]["user"]["role"] == "admin"
        assert len(directory.users) == 1

        monkeypatch.setattr(settings, "access_requests_per_hour", 4)
        assert (await client.post(path, json=body)).status_code == 202
        [retry] = (await client.get(admin, params={"status": "new"})).json()
        assert (
            await client.post(
                f"{admin}/{retry['id']}/approve",
                json={"slug": "other", "credits": 0},
            )
        ).status_code == 409
        assert "client-other" not in directory.groups
        resumed = await client.post(
            f"{admin}/{retry['id']}/approve", json={"slug": "atlas", "credits": 0}
        )
        assert resumed.status_code == 200
        assert resumed.json()["invited"] is None
        assert resumed.json()["user_id"] == approved.json()["user_id"]
        assert (
            await client.post(path, json=body | {"email": "decline@example.test"})
        ).status_code == 202
        [decline] = (await client.get(admin, params={"status": "new"})).json()
        result = await client.post(
            f"{admin}/{decline['id']}/decline", json={"note": "Not eligible."}
        )
        assert result.json()["status"] == "declined"

    [usage] = await core_store.list_credit_usage(
        account_id="client-atlas", include_all=False, limit=10, offset=0
    )
    assert usage.balance == 14
    events = await core_store.list_audit_events()
    assert [event.action for event in events] == [
        "credits.granted",
        "access.approved",
        "access.approved",
        "access.declined",
    ]

    old = datetime.now(UTC) - timedelta(days=100)
    await db_session.execute(
        update(AccessRequest).where(AccessRequest.id == decline["id"]).values(decided_at=old)
    )
    await db_session.execute(update(AccessRequestWindow).values(started_at=old))
    await db_session.commit()
    await prune_access_requests(None, TASK_CONTEXT)
    assert await core_store.list_access_requests(status="declined", limit=10, offset=0) == []
    assert len(await core_store.list_access_requests(status="approved", limit=10, offset=0)) == 2
    assert await db_session.scalar(select(func.count()).select_from(AccessRequestWindow)) == 0
