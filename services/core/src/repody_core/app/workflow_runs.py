"""Submit a new case and its pipeline in the same database transaction."""

import asyncio
import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import PurePosixPath

import structlog

from repody_common.contracts import ArtifactRef, CaseRef
from repody_common.ids import new_id
from repody_common.ports import EntitlementProvider
from repody_core.app import cases, pipelines, workflows
from repody_core.app.page_count import cut_pdf_parts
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
from repody_core.schemas.cases import ArtifactResponse, CaseResponse, CreateCaseRequest
from repody_core.schemas.pipelines import (
    DraftWorkflowStage,
    FinalizeIdpStageInput,
    FinalizeIdpStageOutput,
    FourEyesGateStage,
    FraudPostVerifyStage,
    FraudPreCheckStage,
    FraudScanStage,
    IdpDocumentAssignment,
    IdpDocumentsStage,
    IdpWorkflowStageRequest,
    LaunchPipelineRequest,
    PipelineRunResponse,
    PipelineStage,
    PipelineTaskInput,
    PublishedWorkflowStage,
    RequestedPipelineStage,
    SplitCase,
    SplitChildPlan,
    StartPipelineRequest,
    UploadedWorkflowStage,
    WorkflowSourceAssignment,
)
from repody_core.settings import get_settings

log = structlog.get_logger(__name__)
SPLIT_ACTOR = "system:split"
_FRAUD_STAGES = (FraudPreCheckStage, FraudPostVerifyStage, FraudScanStage)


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
    run, task_input = await _create_run(
        store,
        entitlements,
        storage,
        actor_sub=actor_sub,
        is_platform_admin=is_platform_admin,
        uploads=uploads,
        new_case=CreateCaseRequest(
            account_id=account_id,
            external_ref=request.external_ref,
            input_payload=request.input_payload,
        ),
        stages=lambda case: _bind_sources(request, case),
        submission=submission,
    )
    if task_input is None:
        return run
    return await pipelines.dispatch_prepared_pipeline(store, dispatcher, run, task_input)


async def _create_run(
    store: CoreStore,
    entitlements: EntitlementProvider,
    storage: CaseArtifactStorage,
    *,
    actor_sub: str,
    is_platform_admin: bool,
    uploads: tuple[cases.SourceUpload, ...],
    new_case: CreateCaseRequest,
    stages: Callable[[CaseResponse], StartPipelineRequest],
    submission: SubmissionIdentity | None,
) -> tuple[PipelineRunResponse, PipelineTaskInput | None]:
    """A queued run on a new case; without an input when the same submission already made one."""
    account_id = new_case.account_id
    case = await cases.create_case(
        store,
        actor_sub=actor_sub,
        account_id=account_id,
        request=new_case,
        uploads=uploads,
        storage=storage,
        is_platform_admin=is_platform_admin,
        commit=False,
        record_audit=False,
    )
    try:
        return await pipelines.prepare_pipeline(
            store,
            entitlements,
            case_id=case.id,
            actor_sub=actor_sub,
            account_id=account_id,
            request=stages(case),
            submission=submission,
            is_platform_admin=is_platform_admin,
            record_case_created_audit=True,
            case_artifact_count=len(case.artifacts),
        )
    except DuplicatePipelineSubmissionError as exc:
        await cases.cleanup_source_uploads(storage, case)
        return exc.existing, None
    except CommitUnconfirmedError:
        raise
    except Exception:
        await cases.cleanup_source_uploads(storage, case)
        raise


async def _cleanup_child_uploads(
    storage: CaseArtifactStorage, uploaded: list[tuple[str, list[str]]]
) -> None:
    for child_case_id, keys in uploaded:
        await cases.cleanup_stored_keys(storage, child_case_id, keys)


async def commit_split_invoices(
    store: CoreStore,
    entitlements: EntitlementProvider,
    storage: CaseArtifactStorage,
    *,
    payload: FinalizeIdpStageInput,
    case: CaseResponse,
    run: PipelineRunResponse,
    starts: list[int],
) -> FinalizeIdpStageOutput | None:
    """Atomically cut ``case`` into one child case per invoice and settle the parent at 0 pages.

    Transfers the parent's active credit reservation to the children inside one transaction so an
    ``N``-page split never requires ``2N`` credits and never commits partial children that double-
    bill. Returns ``None`` when splitting is not applicable or cannot be admitted atomically (the
    caller falls back to billing the parent once).
    """
    stage_index = payload.stage_index
    inspected = {s.document_type for s in run.stages[:stage_index] if isinstance(s, _FRAUD_STAGES)}
    to_inspect = {s.document_type for s in run.stages[stage_index:] if isinstance(s, _FRAUD_STAGES)}
    if to_inspect - inspected:
        return None
    sources = [artifact for artifact in case.artifacts if artifact.is_current_source]
    if len(sources) != 1:
        return None
    source = sources[0]
    data, mime_type = await cases.read_verified_artifact(storage, source)
    try:
        parts = await asyncio.to_thread(cut_pdf_parts, data, starts)
    except Exception as exc:  # noqa: BLE001 - a damaged PDF: a person splits it
        log.warning("invoice_split_failed", case_id=case.id, reason=type(exc).__name__)
        return None

    name = PurePosixPath(source.storage_key).stem
    state = entitlements.current()
    settings = get_settings()
    plans: list[SplitChildPlan] = []
    uploaded: list[tuple[str, list[str]]] = []
    try:
        for index, (first, last, part_bytes) in enumerate(parts, 1):
            child_case_id = new_id("case")
            reference = f"{(case.external_ref or name)[:230]} · {index}/{len(parts)}"
            upload = cases.SourceUpload(f"{name}-{first}-{last}.pdf", part_bytes, mime_type)
            artifacts, keys = await cases.store_source_uploads(storage, child_case_id, (upload,))
            uploaded.append((child_case_id, keys))
            artifact = artifacts[0]
            artifact_id = new_id("art")
            now = datetime.now(UTC)
            child_case = CaseResponse(
                id=child_case_id,
                account_id=case.account_id,
                external_ref=reference,
                input_payload=case.input_payload,
                status="open",
                created_by=SPLIT_ACTOR,
                created_at=now,
                updated_at=now,
                artifacts=[
                    ArtifactResponse(
                        id=artifact_id,
                        case_id=child_case_id,
                        module="core",
                        kind="source_document",
                        storage_key=artifact.storage_key,
                        bucket=artifact.bucket,
                        sha256=artifact.sha256,
                        mime_type=artifact.mime_type,
                        byte_size=artifact.byte_size,
                        page_count=artifact.page_count,
                        created_at=now,
                    )
                ],
            )
            requested = _same_stages(run, source.id, child_case)
            resolved = await pipelines._resolve_requested_stages(
                store, requested, account_id=case.account_id, state=state
            )
            await pipelines._validate_stages(store, child_case, resolved, state)
            page_limits = (
                {
                    artifact_id: pipelines._page_limit(
                        child_case.artifacts[0], settings.credit_page_limit
                    )
                }
                if settings.credits_enforced and case.account_id is not None
                else {}
            )
            credit_holds = pipelines._credit_holds(resolved, page_limits) if page_limits else {}
            pipeline_id = new_id("pipe")
            task_input = PipelineTaskInput(
                pipeline_run_id=pipeline_id,
                case=CaseRef(
                    case_id=child_case_id,
                    account_id=case.account_id,
                    external_ref=reference,
                    input_payload=case.input_payload,
                    artifacts=[
                        ArtifactRef(
                            artifact_id=artifact_id,
                            module="core",
                            kind="source_document",
                            storage_key=artifact.storage_key,
                            bucket=artifact.bucket,
                            sha256=artifact.sha256,
                            mime_type=artifact.mime_type,
                            byte_size=artifact.byte_size,
                        )
                    ],
                ),
                stages=resolved,
                approval_sla_hours=settings.approval_sla_hours,
                idp_page_limit=settings.credit_page_limit if credit_holds else None,
                idp_document_page_limits=page_limits if credit_holds else {},
            )
            pipelines.check_task_payload(task_input)
            submission = submission_identity(
                scoped_key("split", case.account_id, run.id, f"{stage_index}:{first}-{last}"), ()
            )
            if submission is None:
                raise RuntimeError("split submission identity missing")
            plans.append(
                SplitChildPlan(
                    case_id=child_case_id,
                    external_ref=reference,
                    first_page=first,
                    last_page=last,
                    input_payload=case.input_payload,
                    artifact_id=artifact_id,
                    artifact=artifact,
                    pipeline_id=pipeline_id,
                    stages=[s.model_dump(mode="json") for s in resolved],
                    dispatch_input=task_input,
                    idempotency_key=submission.key,
                    request_sha256=submission.request_sha256,
                    credit_holds=credit_holds,
                    has_fraud_stage=any(isinstance(s, _FRAUD_STAGES) for s in resolved),
                )
            )
        split_cases = [
            SplitCase(
                case_id=plan.case_id,
                external_ref=plan.external_ref,
                first_page=plan.first_page,
                last_page=plan.last_page,
            )
            for plan in plans
        ]
        record, summary = pipelines.build_split_record(payload, split_cases)
        handoff, committed_new = await store.commit_idp_split(
            record=record,
            summary=summary,
            children=plans,
            actor_sub=SPLIT_ACTOR,
            fraud_hourly_limit=settings.fraud_scans_per_hour,
        )
        if not committed_new:
            await _cleanup_child_uploads(storage, uploaded)
        return handoff
    except ConflictError:
        await _cleanup_child_uploads(storage, uploaded)
        raise
    except CoreError as exc:
        await _cleanup_child_uploads(storage, uploaded)
        log.warning("invoice_split_stopped", case_id=case.id, started=0, why=exc.code)
        return None
    except Exception:
        await _cleanup_child_uploads(storage, uploaded)
        raise


def _same_stages(run: PipelineRunResponse, source: str, case: CaseResponse) -> StartPipelineRequest:
    """The stages of ``run``, its workflow at the same version, on the one document of ``case``."""
    again: list[RequestedPipelineStage] = []
    for stage in run.stages:
        asked = _requested_again(stage, {source: case.artifacts[0].id}, [])
        if isinstance(stage, PublishedWorkflowStage) and isinstance(asked, IdpWorkflowStageRequest):
            asked = asked.model_copy(update={"workflow_version": stage.workflow_version})
        again.append(asked)
    return StartPipelineRequest(stages=again)
