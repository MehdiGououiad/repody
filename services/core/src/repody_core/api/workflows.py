"""Core workflow drafts and immutable published versions."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from repody_common.contracts import MAX_TASK_PAYLOAD_BYTES
from repody_core.api.deps import EntitlementDep, StoreDep, require
from repody_core.app import workflows as app_workflows
from repody_core.app.document_rules import describe_workflow_rules
from repody_core.infra.auth import CoreUser
from repody_core.schemas.errors import ForbiddenError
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
)


def require_idp(entitlements: EntitlementDep) -> None:
    if not entitlements.current().has_module("idp"):
        raise ForbiddenError("Module 'idp' is not enabled and licensed for this installation.")


router = APIRouter(prefix="/workflows", tags=["workflows"], dependencies=[Depends(require_idp)])
Reader = Annotated[CoreUser, require("case:read")]
Writer = Annotated[CoreUser, require("case:write")]
Archiver = Annotated[CoreUser, require("workflow:delete")]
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


@router.post("", status_code=201, max_body_size=_DRAFT_BODY_LIMIT)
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
async def get_workflow(workflow_id: str, store: StoreDep, user: Reader) -> WorkflowResponse:
    return await store.get_workflow(workflow_id, account=user.account)


@router.put("/{workflow_id}/draft", max_body_size=_DRAFT_BODY_LIMIT)
async def update_workflow(
    workflow_id: str, body: UpdateWorkflowDraft, store: StoreDep, user: Writer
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
    workflow_id: str, body: DuplicateWorkflowRequest, store: StoreDep, user: Writer
) -> WorkflowResponse:
    return await app_workflows.duplicate_workflow(
        store, workflow_id, name=body.name, account=user.account, actor_sub=user.subject
    )


@router.delete("/{workflow_id}", status_code=204)
async def archive_workflow(workflow_id: str, store: StoreDep, user: Archiver) -> None:
    await store.archive_workflow(workflow_id, account=user.account, actor_sub=user.subject)


@router.post("/{workflow_id}/publish")
async def publish_workflow(
    workflow_id: str, body: PublishWorkflowRequest, store: StoreDep, user: Writer
) -> WorkflowVersionResponse:
    return await app_workflows.publish_workflow(
        store,
        workflow_id,
        expected_revision=body.expected_revision,
        account=user.account,
        actor_sub=user.subject,
    )


@router.get("/{workflow_id}/versions/{version}")
async def get_workflow_version(
    workflow_id: str, version: int, store: StoreDep, user: Reader
) -> WorkflowVersionResponse:
    return await store.get_workflow_version(
        workflow_id, version=version, account=user.account, include_archived=True
    )
