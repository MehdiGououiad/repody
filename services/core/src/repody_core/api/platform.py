"""Health, operational summary, and offline license entitlements endpoints."""

import asyncio
from collections.abc import Awaitable
from typing import Annotated

import structlog
from fastapi import APIRouter, Response

from repody_common.entitlements import EntitlementState
from repody_core.api.deps import EntitlementDep, HealthProbeDep, StoreDep, require
from repody_core.app import capabilities as app_capabilities
from repody_core.app import cases as app_cases
from repody_core.domain.identity import CoreUser
from repody_core.schemas.audit import (
    ActorResponse,
    CoreHealthResponse,
    PersonResponse,
    PlatformModulesResponse,
    PlatformSummaryResponse,
)
from repody_core.schemas.capabilities import PlatformCapabilitiesResponse
from repody_core.settings import get_settings
from repody_rules import Catalog, catalog

log = structlog.get_logger(__name__)
router = APIRouter(tags=["platform"])


@router.get("/catalog")
async def get_catalog() -> Catalog:
    """Return the NuExtract field type taxonomy and rule operators for workflow authoring."""
    return catalog()


@router.get("/healthz/live")
async def live() -> CoreHealthResponse:
    """Process liveness probe (no database check)."""
    return CoreHealthResponse(status="ok", oidc_enabled=get_settings().oidc_enabled)


async def _run_probe(name: str, check: Awaitable[bool]) -> bool:
    try:
        return await check
    except Exception:  # any dependency error means not ready
        log.warning("core_health_check_failed", dependency=name, exc_info=True)
        return False


@router.get("/healthz")
async def ready(response: Response, probe: HealthProbeDep) -> CoreHealthResponse:
    """Readiness probe verifying Postgres, object storage, and (when enabled) Hatchet."""
    settings = get_settings()
    timeout = settings.health_timeout_seconds
    if settings.hatchet_enabled:
        database, storage, hatchet_ok = await asyncio.gather(
            _run_probe("database", probe.check_database(timeout_seconds=timeout)),
            _run_probe("storage", probe.check_storage(timeout_seconds=timeout)),
            _run_probe("hatchet", probe.check_hatchet(timeout_seconds=timeout)),
        )
        hatchet: bool | None = hatchet_ok
    else:
        database, storage = await asyncio.gather(
            _run_probe("database", probe.check_database(timeout_seconds=timeout)),
            _run_probe("storage", probe.check_storage(timeout_seconds=timeout)),
        )
        hatchet = None
    all_ready = database and storage and (hatchet is not False)
    status = "ok" if all_ready else "degraded"
    if status == "degraded":
        response.status_code = 503
    return CoreHealthResponse(
        status=status,
        database=database,
        storage=storage,
        hatchet=hatchet,
        oidc_enabled=settings.oidc_enabled,
    )


@router.get("/platform/modules")
async def get_available_modules(provider: EntitlementDep) -> PlatformModulesResponse:
    """Return the operational module IDs for internal routing and navigation."""
    state = provider.current()
    return PlatformModulesResponse(
        status=state.status,
        modules=state.modules if state.is_operational else (),
    )


@router.get("/platform/entitlements", dependencies=[require("case:read")])
async def get_entitlements(provider: EntitlementDep) -> EntitlementState:
    """Return the verified offline Ed25519 license state and active modules."""
    return provider.current()


@router.get("/platform/capabilities", dependencies=[require("case:read")])
async def get_platform_capabilities(provider: EntitlementDep) -> PlatformCapabilitiesResponse:
    """Return effective capability descriptors, inputs/outputs, metering units, and availability."""
    return app_capabilities.resolve_effective_capabilities(
        provider.current(),
        installed_modules=get_settings().enabled_modules,
    )


@router.get("/platform/me")
async def get_actor(
    store: StoreDep, user: Annotated[CoreUser, require("case:read")]
) -> ActorResponse:
    """Return the caller's subject, company and permissions."""
    if user.name:
        await store.remember_person(subject=user.subject, account=user.account, name=user.name)
    return ActorResponse(
        subject=user.subject, account_id=user.account, permissions=sorted(user.permissions)
    )


@router.get("/platform/people")
async def list_people(
    store: StoreDep, user: Annotated[CoreUser, require("case:read")]
) -> list[PersonResponse]:
    """Name the people of the caller's company who have signed in."""
    return await store.list_people(account=user.account)


@router.get("/platform/summary")
async def get_platform_summary(
    store: StoreDep,
    provider: EntitlementDep,
    user: Annotated[CoreUser, require("case:read")],
) -> PlatformSummaryResponse:
    """Return operational case/approval/audit counts and verified license status."""
    return await app_cases.get_platform_summary(
        store,
        account_id=user.account,
        license_status=provider.current().status,
    )
