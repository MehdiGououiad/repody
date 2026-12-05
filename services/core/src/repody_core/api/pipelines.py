"""Durable multi-module pipeline routes."""

from typing import Annotated

from fastapi import APIRouter

from repody_core.api.deps import DispatcherDep, EntitlementDep, StoreDep, require
from repody_core.app import pipelines as app_pipelines
from repody_core.infra.auth import CoreUser
from repody_core.schemas.errors import CoreError
from repody_core.schemas.pipelines import (
    IdpPipelineStage,
    PipelineRunResponse,
    StartPipelineRequest,
)
from repody_core.settings import get_settings

router = APIRouter(tags=["pipelines"])


@router.get("/cases/{case_id}/pipelines")
async def list_case_pipelines(
    case_id: str,
    store: StoreDep,
    user: Annotated[CoreUser, require("case:read")],
) -> list[PipelineRunResponse]:
    """List pipeline runs attached to a case ordered newest first."""
    return await app_pipelines.list_case_pipelines(
        store,
        case_id=case_id,
        account_id=user.account,
    )


@router.post(
    "/cases/{case_id}/pipelines",
    status_code=202,
    responses={402: {"description": "The account cannot reserve credits for extraction."}},
)
async def start_pipeline(
    case_id: str,
    body: StartPipelineRequest,
    store: StoreDep,
    dispatcher: DispatcherDep,
    entitlements: EntitlementDep,
    user: Annotated[CoreUser, require("case:write")],
) -> PipelineRunResponse:
    """Start a durable cross-module pipeline for an existing case."""
    if not get_settings().allow_legacy_idp_stage and any(
        isinstance(stage, IdpPipelineStage) for stage in body.stages
    ):
        raise CoreError(422, "Use a published Core workflow or document templates for extraction.")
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
    pipeline_id: str,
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
    pipeline_id: str,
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
