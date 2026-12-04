"""Core persists workflow drafts, published snapshots, and tenant ownership."""

import pytest

from repody_core.app import workflows
from repody_core.app.ports import WorkflowStore
from repody_core.schemas.errors import ConflictError, NotFoundError
from repody_core.schemas.pipelines import IdpWorkflowStageRequest, WorkflowSourceAssignment
from repody_core.schemas.workflows import UpdateWorkflowDraft, WorkflowDraft


async def test_pipeline_uses_published_workflow_until_the_next_publish(
    core_store: WorkflowStore,
) -> None:
    draft = WorkflowDraft.model_validate(
        {
            "name": "Invoices",
            "definition": {"documents": [{"id": "invoice", "markdownExtraction": True}]},
        }
    )
    created = await workflows.create_workflow(
        core_store, draft, account="tenant-a", actor_sub="maker"
    )
    request = IdpWorkflowStageRequest(
        workflow_id=created.id,
        documents=[WorkflowSourceAssignment(artifact_id="invoice-pdf", template_id="invoice")],
    )
    with pytest.raises(ConflictError, match="Publish"):
        await workflows.resolve_workflow_stage(core_store, request, account="tenant-a")

    initial = await workflows.publish_workflow(
        core_store, created.id, expected_revision=1, account="tenant-a", actor_sub="maker"
    )
    repeated = await workflows.publish_workflow(
        core_store, created.id, expected_revision=1, account="tenant-a", actor_sub="maker"
    )
    assert repeated == initial
    changed = UpdateWorkflowDraft.model_validate(
        {
            "name": "Invoices v2",
            "expected_revision": 1,
            "definition": {
                "documents": [
                    {"id": "invoice", "documentType": "Invoice v2", "markdownExtraction": True}
                ]
            },
        }
    )
    await workflows.update_workflow(
        core_store, created.id, changed, account="tenant-a", actor_sub="maker"
    )
    still_initial = await workflows.resolve_workflow_stage(core_store, request, account="tenant-a")
    assert still_initial.workflow_version == 1
    assert still_initial.documents[0].template.document_type == ""

    with pytest.raises(ConflictError, match="Reload"):
        await workflows.publish_workflow(
            core_store, created.id, expected_revision=1, account="tenant-a", actor_sub="maker"
        )
    current = await workflows.publish_workflow(
        core_store, created.id, expected_revision=2, account="tenant-a", actor_sub="maker"
    )
    assert current.version == 2
    assert (
        await core_store.get_workflow_version(created.id, version=1, account="tenant-a")
    ) == initial
    latest = await workflows.resolve_workflow_stage(core_store, request, account="tenant-a")
    assert latest.workflow_version == 2
    assert latest.documents[0].template.document_type == "Invoice v2"

    with pytest.raises(NotFoundError):
        await workflows.resolve_workflow_stage(core_store, request, account="tenant-b")
    with pytest.raises(NotFoundError):
        await workflows.resolve_workflow_stage(core_store, request, account=None)
