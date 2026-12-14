"""Composition root wiring concrete infrastructure adapters into API dependency ports."""

import asyncio
from collections.abc import AsyncIterator

from fastapi import FastAPI, HTTPException

from repody_common.ports import EntitlementProvider
from repody_core.api import deps
from repody_core.app.ports import (
    CaseArtifactStorage,
    CoreStore,
    EventPublisher,
    HealthProbe,
    PipelineDispatcher,
    TokenVerifier,
)
from repody_core.domain.identity import CoreUser
from repody_core.infra import db
from repody_core.infra.auth import InvalidTokenError, user_from_token
from repody_core.infra.entitlements import EnvEntitlementProvider
from repody_core.infra.queue import HatchetEventPublisher
from repody_core.infra.storage import get_case_storage as infra_case_storage
from repody_core.infra.uow import SqlUnitOfWork
from repody_core.settings import get_settings


class _KeycloakTokenVerifier:
    def verify(self, token: str) -> CoreUser | None:
        try:
            return user_from_token(token)
        except InvalidTokenError:
            return None


class _PostgresHealthProbe:
    async def check_database(self, *, timeout_seconds: float) -> bool:
        async with asyncio.timeout(timeout_seconds):
            async with SqlUnitOfWork(is_platform_admin=True) as store:
                await store.ping()
        return True


async def provide_store(user: deps.OptionalUser) -> AsyncIterator[CoreStore]:
    """Yield a request-scoped ``SqlCoreStore`` bound to the caller's Postgres RLS context."""
    if user is None:
        tenant_id, is_platform_admin = None, False
    else:
        tenant_id = user.account
        is_platform_admin = user.is_platform_admin or (
            get_settings().tenancy == "single" and user.account is None and bool(user.roles)
        )
    async with SqlUnitOfWork(tenant_id=tenant_id, is_platform_admin=is_platform_admin) as store:
        yield store


async def provide_public_store() -> AsyncIterator[CoreStore]:
    """Yield an unauthenticated ``SqlCoreStore`` (no tenant, no platform-admin RLS)."""
    async with SqlUnitOfWork(tenant_id=None, is_platform_admin=False) as store:
        yield store


def provide_case_storage() -> CaseArtifactStorage:
    return infra_case_storage()


def provide_publisher() -> EventPublisher:
    return HatchetEventPublisher()


def provide_dispatcher() -> PipelineDispatcher:
    if not get_settings().hatchet_enabled:
        raise HTTPException(503, "Pipeline scheduling is disabled.")
    return HatchetEventPublisher()


def provide_entitlement_provider() -> EntitlementProvider:
    return EnvEntitlementProvider()


def provide_token_verifier() -> TokenVerifier:
    return _KeycloakTokenVerifier()


def provide_health_probe() -> HealthProbe:
    return _PostgresHealthProbe()


def wire_dependencies(app: FastAPI) -> None:
    """Bind all concrete infra providers to the abstract API dependency stubs."""
    app.dependency_overrides[deps.get_store] = provide_store
    app.dependency_overrides[deps.get_public_store] = provide_public_store
    app.dependency_overrides[deps.get_case_storage] = provide_case_storage
    app.dependency_overrides[deps.get_publisher] = provide_publisher
    app.dependency_overrides[deps.get_dispatcher] = provide_dispatcher
    app.dependency_overrides[deps.get_entitlement_provider] = provide_entitlement_provider
    app.dependency_overrides[deps.get_token_verifier] = provide_token_verifier
    app.dependency_overrides[deps.get_health_probe] = provide_health_probe


async def dispose_database() -> None:
    await db.get_engine().dispose()
