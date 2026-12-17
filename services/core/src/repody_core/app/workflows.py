"""Core workflow editing and publishing use cases."""

from collections.abc import Iterable

from repody_common.contracts import MAX_TASK_PAYLOAD_BYTES
from repody_common.document_templates import DocumentDef
from repody_core.app.document_rules import validate_workflow
from repody_core.app.ports import WorkflowStore
from repody_core.domain.errors import ConflictError, CoreError, NotFoundError
from repody_core.schemas.pipelines import (
    IdpDocumentAssignment,
    IdpWorkflowStageRequest,
    PublishedWorkflowStage,
)
from repody_core.schemas.workflows import (
    UpdateWorkflowDraft,
    WorkflowDefinition,
    WorkflowDraft,
    WorkflowResponse,
    WorkflowVersionResponse,
)


def _validate_draft(definition: WorkflowDefinition) -> None:
    if len(definition.model_dump_json().encode()) > MAX_TASK_PAYLOAD_BYTES:
        raise CoreError(422, "The workflow definition exceeds the 256 KiB task payload limit.")
    validate_workflow(definition)


async def create_workflow(
    store: WorkflowStore, draft: WorkflowDraft, *, account: str | None, actor_sub: str
) -> WorkflowResponse:
    _validate_draft(draft.definition)
    return await store.create_workflow(draft, account=account, actor_sub=actor_sub)


async def duplicate_workflow(
    store: WorkflowStore,
    workflow_id: str,
    *,
    name: str,
    account: str | None,
    actor_sub: str,
) -> WorkflowResponse:
    source = await store.get_workflow(workflow_id, account=account)
    return await create_workflow(
        store,
        WorkflowDraft(name=name, definition=source.definition),
        account=account,
        actor_sub=actor_sub,
    )


async def update_workflow(
    store: WorkflowStore,
    workflow_id: str,
    draft: UpdateWorkflowDraft,
    *,
    account: str | None,
    actor_sub: str,
) -> WorkflowResponse:
    _validate_draft(draft.definition)
    return await store.update_workflow(workflow_id, draft, account=account, actor_sub=actor_sub)


async def publish_workflow(
    store: WorkflowStore,
    workflow_id: str,
    *,
    expected_revision: int,
    account: str | None,
    actor_sub: str,
) -> WorkflowVersionResponse:
    draft = await store.get_workflow(workflow_id, account=account)
    if draft.revision != expected_revision:
        raise ConflictError("The draft changed. Reload before publishing.", code="draft_changed")
    if not draft.definition.documents or any(
        not d.wants_extraction for d in draft.definition.documents
    ):
        raise CoreError(
            422,
            "Include at least one document, with fields or Markdown in every template.",
            code="workflow_incomplete",
        )
    _validate_draft(draft.definition)
    return await store.publish_workflow(
        workflow_id, expected_revision=expected_revision, account=account, actor_sub=actor_sub
    )


def assigned_workflow_templates(
    definition: WorkflowDefinition, template_ids: Iterable[str]
) -> dict[str, DocumentDef]:
    templates = {document.id: document for document in definition.documents}
    if set(templates) != set(template_ids):
        raise CoreError(
            422,
            "Assign at least one source to each template in the published workflow.",
            code="template_without_file",
        )
    return templates


async def resolve_workflow_stage(
    store: WorkflowStore, stage: IdpWorkflowStageRequest, *, account: str | None
) -> PublishedWorkflowStage:
    snapshot = await store.get_workflow_version(
        stage.workflow_id, version=stage.workflow_version, account=account
    )
    if snapshot.account_id != account:
        raise NotFoundError("Workflow was not found for this case.")
    definition = snapshot.definition
    templates = assigned_workflow_templates(
        definition, (entry.template_id for entry in stage.documents)
    )
    if len({entry.artifact_id for entry in stage.documents}) != len(stage.documents):
        raise CoreError(422, "Assign each source document only once per stage.")
    return PublishedWorkflowStage(
        workflow_id=snapshot.workflow_id,
        workflow_version=snapshot.version,
        documents=[
            IdpDocumentAssignment(
                artifact_id=entry.artifact_id, template=templates[entry.template_id]
            )
            for entry in stage.documents
        ],
        rules=definition.rules,
        locale=definition.locale,
        timezone=definition.timezone,
        always_approve=definition.always_approve,
    )
