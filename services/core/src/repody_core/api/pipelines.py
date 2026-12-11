"""Durable multi-module pipeline routes."""

from typing import Annotated

from fastapi import APIRouter, Path, Query

from repody_core.api.deps import DispatcherDep, EntitlementDep, StoreDep, require
from repody_core.api.fraud import FRAUD_LIMIT_RESPONSE
from repody_core.app import pipelines as app_pipelines
from repody_core.domain.identity import CoreUser
from repody_core.schemas.pipelines import (
    PipelineRunResponse,
    StartPipelineRequest,
)

router = APIRouter(tags=["pipelines"])
ResourceId = Annotated[str, Path(min_length=1, max_length=128)]


@router.get("/cases/{case_id}/pipelines")
async def list_case_pipelines(
    case_id: ResourceId,
    store: StoreDep,
    user: Annotated[CoreUser, require("case:read")],
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[PipelineRunResponse]:
    """List pipeline runs attached to a case ordered newest first."""
    return await app_pipelines.list_case_pipelines(
        store,
        case_id=case_id,
        account_id=user.account,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/cases/{case_id}/pipelines",
    status_code=202,
    responses={
        429: FRAUD_LIMIT_RESPONSE,
        402: {"description": "The account cannot reserve credits for extraction."},
    },
)
async def start_pipeline(
    case_id: ResourceId,
    body: StartPipelineRequest,
    store: StoreDep,
    dispatcher: DispatcherDep,
    entitlements: EntitlementDep,
    user: Annotated[CoreUser, require("case:write")],
) -> PipelineRunResponse:
    """Start a durable cross-module pipeline for an existing case."""
    return await app_pipelines.start_pipeline(
        store,
        dispatcher,
        entitlements,
        case_id=case_id,
        actor_sub=user.subject,
        account_id=user.account,
        request=body,
        is_platform_admin=user.is_platform_admin,
    )


@router.get("/pipelines/{pipeline_id}")
async def get_pipeline(
    pipeline_id: ResourceId,
    store: StoreDep,
    user: Annotated[CoreUser, require("case:read")],
) -> PipelineRunResponse:
    """Retrieve a pipeline run scoped to the caller's account."""
    return await app_pipelines.get_pipeline(
        store,
        pipeline_id=pipeline_id,
        account_id=user.account,
    )


@router.post("/pipelines/{pipeline_id}/cancel")
async def cancel_pipeline(
    pipeline_id: ResourceId,
    store: StoreDep,
    dispatcher: DispatcherDep,
    user: Annotated[CoreUser, require("case:write")],
) -> PipelineRunResponse:
    """Cancel a non-terminal pipeline run and signal Hatchet."""
    return await app_pipelines.cancel_pipeline(
        store,
        dispatcher,
        pipeline_id=pipeline_id,
        actor_sub=user.subject,
        account_id=user.account,
    )
