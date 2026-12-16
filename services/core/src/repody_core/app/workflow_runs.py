"""Submit a new case and its pipeline in the same database transaction."""

import hashlib
import json

from repody_common.ports import EntitlementProvider
from repody_core.app import cases, pipelines, workflows
from repody_core.app.ports import CaseArtifactStorage, CoreStore, PipelineDispatcher
from repody_core.app.submissions import find_pipeline_submission, scoped_key, submission_identity
from repody_core.domain.errors import (
    CommitUnconfirmedError,
    ConflictError,
    CoreError,
    DuplicatePipelineSubmissionError,
    ForbiddenError,
)
from repody_core.domain.submission import SubmissionIdentity
from repody_core.schemas.cases import CaseResponse, CreateCaseRequest
from repody_core.schemas.pipelines import (
    DraftWorkflowStage,
    FourEyesGateStage,
    IdpDocumentAssignment,
    IdpDocumentsStage,
    IdpWorkflowStageRequest,
    LaunchPipelineRequest,
    PipelineRunResponse,
    PipelineStage,
    PublishedWorkflowStage,
    RequestedPipelineStage,
    StartPipelineRequest,
    UploadedWorkflowStage,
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

    return await _create_and_dispatch(
        store,
        dispatcher,
        entitlements,
        storage,
        actor_sub=actor_sub,
        account_id=snapshot.account_id,
        is_platform_admin=is_platform_admin,
        uploads=uploads,
        submission=submission,
        request=LaunchPipelineRequest(
            external_ref=external_ref,
            stages=[
                UploadedWorkflowStage(
                    workflow_id=workflow_id,
                    workflow_version=snapshot.version,
                    template_ids=template_ids,
                )
            ],
        ),
    )


async def launch_pipeline(
    store: CoreStore,
    dispatcher: PipelineDispatcher,
    entitlements: EntitlementProvider,
    storage: CaseArtifactStorage,
    *,
    actor_sub: str,
    account_id: str | None,
    is_platform_admin: bool,
    uploads: tuple[cases.SourceUpload, ...],
    request: LaunchPipelineRequest,
    idempotency_key: str,
) -> PipelineRunResponse:
    key = scoped_key("case-launch", account_id, actor_sub, idempotency_key)
    submission = submission_identity(key, uploads, launch=request.model_dump(mode="json"))
    existing = await find_pipeline_submission(
        store, kind="pipeline", account=account_id, submission=submission
    )
    if existing is not None:
        return existing
    for stage in request.stages:
        if isinstance(stage, DraftWorkflowStage) and len(stage.documents) != len(uploads):
            raise CoreError(422, "Provide one sample per draft template, in template order.")
        if isinstance(stage, UploadedWorkflowStage) and len(stage.template_ids) != len(uploads):
            raise CoreError(422, "Provide one workflow template ID for each file, in upload order.")
    return await _create_and_dispatch(
        store,
        dispatcher,
        entitlements,
        storage,
        actor_sub=actor_sub,
        account_id=account_id,
        is_platform_admin=is_platform_admin,
        uploads=uploads,
        submission=submission,
        request=request,
    )


async def rerun_pipeline(
    store: CoreStore,
    dispatcher: PipelineDispatcher,
    entitlements: EntitlementProvider,
    storage: CaseArtifactStorage,
    *,
    pipeline_id: str,
    actor_sub: str,
    account_id: str | None,
    is_platform_admin: bool,
    uploads: tuple[cases.SourceUpload, ...] = (),
    replaces: list[str],
    adds: list[str],
) -> PipelineRunResponse:
    """Start a finished run's stages again on its case, once however often it is asked.

    The first uploads take the place of the documents ``replaces`` names. The others are new
    documents, each read with the template ``adds`` names.
    """
    run = await pipelines.get_pipeline(store, pipeline_id=pipeline_id, account_id=account_id)
    case = await cases.get_case(store, case_id=run.case_id, account_id=account_id)
    submission = submission_identity(
        scoped_key("rerun", case.account_id, "", run.id), uploads, replaces=replaces, adds=adds
    )
    existing = await find_pipeline_submission(
        store, kind="pipeline", account=case.account_id, submission=submission
    )
    if existing is not None:
        return existing
    if len(uploads) != len(replaces) + len(adds):
        raise CoreError(422, "Say for each file which document it replaces, or its template.")
    if not _template_ids(run.stages).issuperset(adds):
        raise CoreError(422, "Choose a template this run reads documents with.")
    replaced: dict[str, str] = {}
    added: list[str] = []
    stored: list[str] = []
    try:
        await _assert_can_rerun(store, run, case)
        if uploads:
            replaced, added, stored = await cases.change_documents(
                store, storage, case=case, actor_sub=actor_sub, replaces=replaces, uploads=uploads
            )
    except ConflictError:
        # The same request, sent twice at once: the other one started the run meanwhile.
        existing = await find_pipeline_submission(
            store, kind="pipeline", account=case.account_id, submission=submission
        )
        if existing is None:
            raise
        return existing
    try:
        new_run, task_input = await pipelines.prepare_pipeline(
            store,
            entitlements,
            case_id=case.id,
            actor_sub=actor_sub,
            account_id=account_id,
            request=StartPipelineRequest(
                stages=[
                    _requested_again(s, replaced, [*zip(added, adds, strict=True)])
                    for s in run.stages
                ]
            ),
            submission=submission,
            is_platform_admin=is_platform_admin,
        )
    except DuplicatePipelineSubmissionError as exc:
        await cases.cleanup_stored_keys(storage, case.id, stored)
        return exc.existing
    except CommitUnconfirmedError:
        raise
    except Exception:
        await cases.cleanup_stored_keys(storage, case.id, stored)
        raise
    return await pipelines.dispatch_prepared_pipeline(store, dispatcher, new_run, task_input)


async def _assert_can_rerun(store: CoreStore, run: PipelineRunResponse, case: CaseResponse) -> None:
    if run.kind != "pipeline":
        raise ConflictError("Only a pipeline run can be run again.")
    if run.finished_at is None:
        raise ConflictError("This run is still in progress.", code="run_in_progress")
    [latest] = await store.list_case_pipelines(case.id, account=case.account_id, limit=1, offset=0)
    if latest.id != run.id:
        raise ConflictError("A newer run exists for this case.", code="newer_run")
    # A rule may reject a case that can be read again; a person's decision is final.
    review = await store.latest_case_approval(case.id)
    if case.status not in ("open", "failed", "rejected", "completed") or (
        review is not None and review.status not in ("approved", "cancelled")
    ):
        raise ConflictError(
            "A person is reviewing or has decided this case. Start a new one.", code="case_decided"
        )


def _template_ids(stages: list[PipelineStage]) -> set[str]:
    return {
        entry.template.id
        for stage in stages
        if isinstance(stage, (PublishedWorkflowStage, IdpDocumentsStage))
        for entry in stage.documents
    }


def _requested_again(
    stage: PipelineStage, replaced: dict[str, str], added: list[tuple[str, str]]
) -> RequestedPipelineStage:
    """``added``: each new document and its template, for every stage that reads with it."""
    if isinstance(stage, (PublishedWorkflowStage, IdpDocumentsStage)):
        templates = {entry.template.id: entry.template for entry in stage.documents}
        documents = [
            (replaced.get(entry.artifact_id, entry.artifact_id), entry.template)
            for entry in stage.documents
        ] + [(document, templates[kind]) for document, kind in added if kind in templates]
        if isinstance(stage, PublishedWorkflowStage):
            # No version: a rule corrected since the first run applies.
            return IdpWorkflowStageRequest(
                workflow_id=stage.workflow_id,
                documents=[
                    WorkflowSourceAssignment(artifact_id=document, template_id=template.id)
                    for document, template in documents
                ],
            )
        return stage.model_copy(
            update={
                "documents": [
                    IdpDocumentAssignment(artifact_id=document, template=template)
                    for document, template in documents
                ]
            }
        )
    if isinstance(stage, FourEyesGateStage):
        return stage.model_copy(update={"approval_id": None})
    return stage


def _bind_sources(request: LaunchPipelineRequest, case: CaseResponse) -> StartPipelineRequest:
    stages: list[RequestedPipelineStage] = []
    for stage in request.stages:
        if isinstance(stage, DraftWorkflowStage):
            stages.append(
                IdpDocumentsStage(
                    documents=[
                        IdpDocumentAssignment(
                            artifact_id=artifact.id, template=stage.documents[artifact.position]
                        )
                        for artifact in case.artifacts
                    ],
                    rules=stage.rules,
                    locale=stage.locale,
                    timezone=stage.timezone,
                )
            )
        elif isinstance(stage, UploadedWorkflowStage):
            stages.append(
                IdpWorkflowStageRequest(
                    workflow_id=stage.workflow_id,
                    workflow_version=stage.workflow_version,
                    documents=[
                        WorkflowSourceAssignment(
                            artifact_id=artifact.id,
                            template_id=stage.template_ids[artifact.position],
                        )
                        for artifact in case.artifacts
                    ],
                )
            )
        else:
            stages.append(stage)
    return StartPipelineRequest(stages=stages)


async def _create_and_dispatch(
    store: CoreStore,
    dispatcher: PipelineDispatcher,
    entitlements: EntitlementProvider,
    storage: CaseArtifactStorage,
    *,
    actor_sub: str,
    account_id: str | None,
    is_platform_admin: bool,
    uploads: tuple[cases.SourceUpload, ...],
    request: LaunchPipelineRequest,
    submission: SubmissionIdentity | None,
) -> PipelineRunResponse:
    case = await cases.create_case(
        store,
        actor_sub=actor_sub,
        account_id=account_id,
        request=CreateCaseRequest(
            account_id=account_id,
            external_ref=request.external_ref,
            input_payload=request.input_payload,
        ),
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
            request=_bind_sources(request, case),
            submission=submission,
            is_platform_admin=is_platform_admin,
            record_case_created_audit=True,
            case_artifact_count=len(case.artifacts),
        )
    except DuplicatePipelineSubmissionError as exc:
        await cases.cleanup_source_uploads(storage, case)
        return exc.existing
    except CommitUnconfirmedError:
        raise
    except Exception:
        await cases.cleanup_source_uploads(storage, case)
        raise
    return await pipelines.dispatch_prepared_pipeline(store, dispatcher, run, task_input)
