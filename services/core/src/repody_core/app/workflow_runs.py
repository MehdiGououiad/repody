"""Submit published document workflows using Core's case and pipeline stores."""

import hashlib
import json

from repody_common.ports import EntitlementProvider
from repody_core.app import cases, pipelines, workflows
from repody_core.app.ports import CaseArtifactStorage, CoreStore, PipelineDispatcher
from repody_core.app.submissions import find_pipeline_submission, submission_identity
from repody_core.domain.errors import CoreError, DuplicatePipelineSubmissionError, ForbiddenError
from repody_core.schemas.cases import CreateCaseRequest
from repody_core.schemas.pipelines import (
    IdpWorkflowStageRequest,
    PipelineRunResponse,
    StartPipelineRequest,
    WorkflowSourceAssignment,
)


async def submit_workflow_run(
    store: CoreStore,
    dispatcher: PipelineDispatcher,
    entitlements: EntitlementProvider,
    storage: CaseArtifactStorage,
    *,
    workflow_id: str,
    actor_sub: str,
    account_id: str | None,
    uploads: tuple[cases.SourceUpload, ...],
    template_ids: list[str],
    workflow_version: int | None,
    external_ref: str | None,
    idempotency_key: str | None,
    is_platform_admin: bool,
) -> PipelineRunResponse:
    if not entitlements.current().has_module("idp"):
        raise ForbiddenError("Module 'idp' is not enabled and licensed for this installation.")
    if not uploads or len(uploads) != len(template_ids):
        raise CoreError(422, "Provide one workflow template ID for each file, in upload order.")

    snapshot = await store.get_workflow_version(
        workflow_id, version=workflow_version, account=account_id
    )
    key = idempotency_key.strip() if idempotency_key else ""
    stored_key = (
        hashlib.sha256(json.dumps([workflow_id, actor_sub, key]).encode()).hexdigest()
        if key
        else None
    )
    # An unpinned retry still identifies the original request after a new publish.
    submission = submission_identity(
        stored_key,
        uploads,
        workflow_id=workflow_id,
        workflow_version=workflow_version,
        template_ids=template_ids,
        external_ref=external_ref,
    )
    existing = await find_pipeline_submission(
        store, kind="pipeline", account=snapshot.account_id, submission=submission
    )
    if existing is not None:
        return existing
    workflows.assigned_workflow_templates(snapshot.definition, template_ids)

    case = await cases.create_case(
        store,
        actor_sub=actor_sub,
        account_id=snapshot.account_id,
        request=CreateCaseRequest(account_id=snapshot.account_id, external_ref=external_ref),
        uploads=uploads,
        storage=storage,
        is_platform_admin=is_platform_admin,
        commit=False,
        record_audit=False,
    )
    try:
        run, task_input = await pipelines.prepare_pipeline(
            store,
            entitlements,
            case_id=case.id,
            actor_sub=actor_sub,
            account_id=account_id,
            request=StartPipelineRequest(
                stages=[
                    IdpWorkflowStageRequest(
                        workflow_id=workflow_id,
                        workflow_version=snapshot.version,
                        documents=[
                            WorkflowSourceAssignment(
                                artifact_id=artifact.id, template_id=template_ids[artifact.position]
                            )
                            for artifact in case.artifacts
                        ],
                    )
                ]
            ),
            submission=submission,
            is_platform_admin=is_platform_admin,
            record_case_created_audit=True,
            case_artifact_count=len(case.artifacts),
        )
    except DuplicatePipelineSubmissionError as exc:
        await cases.cleanup_source_uploads(storage, case)
        return exc.existing
    except Exception:
        await cases.cleanup_source_uploads(storage, case)
        raise
    return await pipelines.dispatch_prepared_pipeline(store, dispatcher, run, task_input)
