"""Composition root wiring concrete infrastructure adapters into API dependency ports."""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import suppress
from urllib.parse import urlsplit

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


def _hatchet_probe_target() -> tuple[str, int] | None:
    """Resolve Hatchet TCP host/port from standard SDK env vars (None for token-only configs)."""
    host_port = os.environ.get("HATCHET_CLIENT_HOST_PORT", "").strip()
    if host_port:
        parsed = urlsplit(host_port if "://" in host_port else f"grpc://{host_port}")
        if parsed.hostname and parsed.port:
            return parsed.hostname, parsed.port
    server_url = os.environ.get("HATCHET_CLIENT_SERVER_URL", "").strip()
    if server_url:
        parsed = urlsplit(server_url)
        if parsed.hostname:
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            return parsed.hostname, port
    return None


class _CoreHealthProbe:
    async def check_database(self, *, timeout_seconds: float) -> bool:
        async with asyncio.timeout(timeout_seconds):
            async with SqlUnitOfWork(is_platform_admin=True) as store:
                await store.ping()
        return True

    async def check_storage(self, *, timeout_seconds: float) -> bool:
        async with asyncio.timeout(timeout_seconds):
            return await infra_case_storage().ping()

    async def check_hatchet(self, *, timeout_seconds: float) -> bool:
        target = _hatchet_probe_target()
        if target is None:
            return bool(
                os.environ.get("HATCHET_CLIENT_TOKEN")
                or os.environ.get("HATCHET_CLIENT_TOKEN_FILE")
            )
        host, port = target
        async with asyncio.timeout(timeout_seconds):
            _, writer = await asyncio.open_connection(host, port)
            writer.close()
            with suppress(Exception):
                await writer.wait_closed()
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
    return _CoreHealthProbe()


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
