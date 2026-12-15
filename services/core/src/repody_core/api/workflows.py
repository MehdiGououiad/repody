"""Core workflow drafts and immutable published versions."""

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Header, Path, Query, Response, UploadFile
from pydantic import Field

from repody_common.contracts import MAX_CASE_FILES, MAX_TASK_PAYLOAD_BYTES
from repody_core.api.cases import (
    MAX_CASE_BYTES,
    STORAGE_UNAVAILABLE,
    read_case_uploads,
)
from repody_core.api.deps import DispatcherDep, EntitlementDep, StorageDep, StoreDep, require
from repody_core.app import workflow_runs
from repody_core.app import workflows as app_workflows
from repody_core.app.document_rules import describe_workflow_rules
from repody_core.domain.errors import ForbiddenError
from repody_core.domain.identity import CoreUser
from repody_core.schemas.pipelines import PipelineRunResponse
from repody_core.schemas.workflows import (
    DuplicateWorkflowRequest,
    PublishWorkflowRequest,
    UpdateWorkflowDraft,
    WorkflowDefinition,
    WorkflowDraft,
    WorkflowResponse,
    WorkflowRuleChecks,
    WorkflowSummary,
    WorkflowVersionResponse,
    WorkflowVersionSummary,
)


def require_idp(entitlements: EntitlementDep) -> None:
    if not entitlements.current().has_module("idp"):
        raise ForbiddenError("Module 'idp' is not enabled and licensed for this installation.")


router = APIRouter(prefix="/workflows", tags=["workflows"], dependencies=[Depends(require_idp)])
Reader = Annotated[CoreUser, require("case:read")]
Writer = Annotated[CoreUser, require("case:write")]
Publisher = Annotated[CoreUser, require("workflow:publish")]
Archiver = Annotated[CoreUser, require("workflow:delete")]
WorkflowId = Annotated[str, Path(min_length=1, max_length=128)]
_DRAFT_BODY_LIMIT = MAX_TASK_PAYLOAD_BYTES + 4096


@router.get("")
async def list_workflows(
    store: StoreDep,
    user: Reader,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
    published_only: bool = False,
    for_new_case: Annotated[
        bool, Query(description="Only workflows for the account a new case would use.")
    ] = False,
) -> list[WorkflowSummary]:
    return await store.list_workflows(
        account=user.account,
        limit=limit,
        offset=offset,
        published_only=published_only,
        for_new_case=for_new_case,
    )


@router.post(
    "",
    status_code=201,
    # FastAPI supports a per-operation body size limit.
    max_body_size=_DRAFT_BODY_LIMIT,  # NOSONAR(S930)
)
async def create_workflow(body: WorkflowDraft, store: StoreDep, user: Writer) -> WorkflowResponse:
    return await app_workflows.create_workflow(
        store, body, account=user.account, actor_sub=user.subject
    )


@router.post(
    "/check-rules",
    dependencies=[require("case:read")],
    max_body_size=_DRAFT_BODY_LIMIT,  # NOSONAR(S930)
)
async def check_rules(body: WorkflowDefinition) -> WorkflowRuleChecks:
    return describe_workflow_rules(body)


@router.get("/{workflow_id}")
async def get_workflow(workflow_id: WorkflowId, store: StoreDep, user: Reader) -> WorkflowResponse:
    return await store.get_workflow(workflow_id, account=user.account)


@router.put("/{workflow_id}/draft", max_body_size=_DRAFT_BODY_LIMIT)  # NOSONAR(S930)
async def update_workflow(
    workflow_id: WorkflowId, body: UpdateWorkflowDraft, store: StoreDep, user: Writer
) -> WorkflowResponse:
    return await app_workflows.update_workflow(
        store, workflow_id, body, account=user.account, actor_sub=user.subject
    )


@router.post(
    "/{workflow_id}/duplicate",
    status_code=201,
    # FastAPI supports route-level request size limits.
    max_body_size=4096,  # NOSONAR(S930)
)
async def duplicate_workflow(
    workflow_id: WorkflowId, body: DuplicateWorkflowRequest, store: StoreDep, user: Writer
) -> WorkflowResponse:
    return await app_workflows.duplicate_workflow(
        store, workflow_id, name=body.name, account=user.account, actor_sub=user.subject
    )


@router.delete("/{workflow_id}", status_code=204)
async def archive_workflow(workflow_id: WorkflowId, store: StoreDep, user: Archiver) -> None:
    await store.archive_workflow(workflow_id, account=user.account, actor_sub=user.subject)


@router.post("/{workflow_id}/publish")
async def publish_workflow(
    workflow_id: WorkflowId, body: PublishWorkflowRequest, store: StoreDep, user: Publisher
) -> WorkflowVersionResponse:
    return await app_workflows.publish_workflow(
        store,
        workflow_id,
        expected_revision=body.expected_revision,
        account=user.account,
        actor_sub=user.subject,
    )


@router.post(
    "/{workflow_id}/runs",
    status_code=202,
    responses={
        503: STORAGE_UNAVAILABLE,
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
        402: {"description": "The account cannot reserve credits for extraction."},
        409: {
            "description": "No published version or the original submission predates request verification."
        },
        413: {"description": "Uploaded files exceed the size limit."},
        415: {"description": "An uploaded file type is unsupported."},
        422: {
            "description": "Invalid template assignments or Idempotency-Key reused with different inputs."
        },
    },
    max_body_size=MAX_CASE_BYTES + 64 * 1024,  # NOSONAR(S930)
)
async def start_workflow_run(
    workflow_id: WorkflowId,
    response: Response,
    user: Writer,
    store: StoreDep,
    dispatcher: DispatcherDep,
    entitlements: EntitlementDep,
    storage: StorageDep,
    files: Annotated[list[UploadFile], File(min_length=1, max_length=MAX_CASE_FILES)],
    documents: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=64)]],
        Form(
            min_length=1,
            max_length=MAX_CASE_FILES,
            description="One published template ID per uploaded file, in the same order.",
        ),
    ],
    workflow_version: Annotated[int | None, Form(ge=1)] = None,
    external_ref: Annotated[str | None, Form(max_length=255)] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", max_length=128)] = None,
) -> PipelineRunResponse:
    """Upload documents and run an immutable workflow version in a new case."""
    run = await workflow_runs.submit_workflow_run(
        store,
        dispatcher,
        entitlements,
        storage,
        workflow_id=workflow_id,
        actor_sub=user.subject,
        account_id=user.account,
        uploads=await read_case_uploads(files),
        template_ids=documents,
        workflow_version=workflow_version,
        external_ref=external_ref,
        idempotency_key=idempotency_key,
        is_platform_admin=user.is_platform_admin,
    )
    # A relative reference also works when the web proxy prefixes Core's paths.
    response.headers["Location"] = f"../../pipelines/{run.id}"
    return run


@router.get("/{workflow_id}/versions")
async def list_workflow_versions(
    workflow_id: WorkflowId,
    store: StoreDep,
    user: Reader,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[WorkflowVersionSummary]:
    """The published versions of a workflow, newest first."""
    return await store.list_workflow_versions(
        workflow_id, account=user.account, limit=limit, offset=offset
    )


@router.get("/{workflow_id}/versions/{version}")
async def get_workflow_version(
    workflow_id: WorkflowId,
    version: Annotated[int, Path(ge=1)],
    store: StoreDep,
    user: Reader,
) -> WorkflowVersionResponse:
    return await store.get_workflow_version(
        workflow_id, version=version, account=user.account, include_archived=True
    )
