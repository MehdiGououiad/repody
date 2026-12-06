"""Health, operational summary, and offline license entitlements endpoints."""

import asyncio
from typing import Annotated

import structlog
from fastapi import APIRouter, Response
from sqlalchemy import text

from repody_common.entitlements import EntitlementState
from repody_core.api.deps import EntitlementDep, StoreDep, require
from repody_core.app import cases as app_cases
from repody_core.infra import db
from repody_core.infra.auth import CoreUser
from repody_core.schemas.audit import (
    ActorResponse,
    CoreHealthResponse,
    PlatformModulesResponse,
    PlatformSummaryResponse,
)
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


@router.get("/healthz")
async def ready(response: Response) -> CoreHealthResponse:
    """Readiness probe verifying Postgres reachability."""
    settings = get_settings()
    database = False
    try:
        async with asyncio.timeout(settings.health_timeout_seconds):
            async with db.get_session_factory()() as session:
                await session.execute(text("SELECT 1"))
            database = True
    except Exception as exc:
        log.warning("core_health_check_failed", error=repr(exc))
    status = "ok" if database else "degraded"
    if status == "degraded":
        response.status_code = 503
    return CoreHealthResponse(
        status=status,
        database=database,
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


@router.get("/platform/me")
async def get_actor(user: Annotated[CoreUser, require("case:read")]) -> ActorResponse:
    """Return the caller's subject and platform capabilities."""
    return ActorResponse(
        subject=user.subject,
        can_edit_workflows=user.can("case:write"),
        can_manage_clients=user.can("clients:manage"),
    )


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
