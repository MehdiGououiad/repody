"""Durable multi-module pipeline routes."""

from typing import Annotated

from fastapi import APIRouter, File, Form, Header, Path, Query, UploadFile
from pydantic import Json, StringConstraints

from repody_common.contracts import MAX_CASE_FILES
from repody_core.api.cases import MAX_MULTIPART_BODY_BYTES, STORAGE_UNAVAILABLE, read_case_uploads
from repody_core.api.deps import DispatcherDep, EntitlementDep, StorageDep, StoreDep, require
from repody_core.api.fraud import FRAUD_LIMIT_RESPONSE
from repody_core.app import pipelines as app_pipelines
from repody_core.app import workflow_runs
from repody_core.domain.identity import CoreUser
from repody_core.schemas.pipelines import (
    LaunchPipelineRequest,
    PipelineRunResponse,
    StartPipelineRequest,
)

router = APIRouter(tags=["pipelines"])
ResourceId = Annotated[str, Path(min_length=1, max_length=128)]


def _text_form_field(schema: dict[str, object]) -> None:
    # Orval sends application/json parts as files. FastAPI expects JSON text here.
    schema.pop("contentMediaType", None)


@router.post(
    "/pipelines",
    status_code=202,
    responses={
        402: {"description": "The account cannot reserve credits for extraction."},
        422: {"description": "Invalid launch or Idempotency-Key reused with different inputs."},
        429: FRAUD_LIMIT_RESPONSE,
        503: STORAGE_UNAVAILABLE,
    },
    max_body_size=MAX_MULTIPART_BODY_BYTES,  # NOSONAR(S930)
)
async def launch_pipeline(
    launch: Annotated[Json[LaunchPipelineRequest], Form(json_schema_extra=_text_form_field)],
    idempotency_key: Annotated[
        str,
        Header(alias="Idempotency-Key"),
        StringConstraints(strip_whitespace=True, min_length=1, max_length=128),
    ],
    store: StoreDep,
    dispatcher: DispatcherDep,
    entitlements: EntitlementDep,
    storage: StorageDep,
    user: Annotated[CoreUser, require("case:write")],
    files: Annotated[list[UploadFile], File(default_factory=list, max_length=MAX_CASE_FILES)],
) -> PipelineRunResponse:
    """Create a case and its run together. Retry the same launch with the same key."""
    return await workflow_runs.launch_pipeline(
        store,
        dispatcher,
        entitlements,
        storage,
        actor_sub=user.subject,
        account_id=user.account,
        is_platform_admin=user.is_platform_admin,
        request=launch,
        uploads=await read_case_uploads(files),
        idempotency_key=idempotency_key,
    )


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


@router.post(
    "/pipelines/{pipeline_id}/rerun",
    status_code=202,
    responses={
        402: {"description": "The account cannot reserve credits for extraction."},
        409: {"description": "The run is in progress, or a person decided the case."},
        422: {"description": "A file names no document of the case to replace and no template."},
        429: FRAUD_LIMIT_RESPONSE,
        503: STORAGE_UNAVAILABLE,
    },
    max_body_size=MAX_MULTIPART_BODY_BYTES,  # NOSONAR(S930)
)
async def rerun_pipeline(
    pipeline_id: ResourceId,
    store: StoreDep,
    dispatcher: DispatcherDep,
    entitlements: EntitlementDep,
    storage: StorageDep,
    user: Annotated[CoreUser, require("case:write")],
    files: Annotated[list[UploadFile], File(default_factory=list, max_length=MAX_CASE_FILES)],
    replaces: Annotated[list[str], Form(default_factory=list, max_length=MAX_CASE_FILES)],
    adds: Annotated[list[str], Form(default_factory=list, max_length=MAX_CASE_FILES)],
) -> PipelineRunResponse:
    """Run a finished pipeline again, with the workflow published now.

    It reads the same documents, except those ``replaces`` names: each is read from the file sent
    in the same position. The files after those are new documents of the case, each read with the
    template ``adds`` names, in order. A run is run again once: repeating the call returns the run
    it started.
    """
    return await workflow_runs.rerun_pipeline(
        store,
        dispatcher,
        entitlements,
        storage,
        pipeline_id=pipeline_id,
        actor_sub=user.subject,
        account_id=user.account,
        is_platform_admin=user.is_platform_admin,
        uploads=await read_case_uploads(files),
        replaces=replaces,
        adds=adds,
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
        can_check=user.can("approval:check"),
    )
