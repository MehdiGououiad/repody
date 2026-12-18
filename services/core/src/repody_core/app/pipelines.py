"""Multi-module durable pipeline use cases and stage orchestration."""

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

import structlog
from pydantic import BaseModel

from repody_common.contracts import (
    MAX_TASK_PAYLOAD_BYTES,
    ArtifactRef,
    CaseRef,
    FraudInspectFileOutput,
    IdpDocumentContext,
    IdpDocumentExtraction,
    IdpExtractDocumentInput,
    IdpExtractDocumentOutput,
)
from repody_common.entitlements import EntitlementState, ModuleId
from repody_common.ids import new_id
from repody_common.ports import EntitlementProvider
from repody_core.app.document_rules import (
    evaluate_document_rules,
    read_extraction_report,
    validate_documents_stage,
)
from repody_core.app.fraud_stage import fraud_stage_record, inspect_sources
from repody_core.app.ports import CaseArtifactStorage, CoreStore, PipelineDispatcher, StageInvoker
from repody_core.app.workflows import resolve_workflow_stage
from repody_core.domain.case_contents import read_case_contents
from repody_core.domain.errors import (
    CoreError,
    DocumentsRefusedError,
    ForbiddenError,
    IncompleteExtractionError,
    NotFoundError,
)
from repody_core.domain.lifecycle import REVIEW_EVIDENCE_FIELDS
from repody_core.domain.review_reasons import REVIEW_REASONS, reading_reasons
from repody_core.domain.submission import SubmissionIdentity
from repody_core.schemas.cases import ArtifactResponse, CaseResponse
from repody_core.schemas.pipelines import (
    FinalizeIdpStageInput,
    FinalizeIdpStageOutput,
    FourEyesGateStage,
    FraudPostVerifyStage,
    FraudPreCheckStage,
    FraudScanStage,
    IdpDocumentsStage,
    IdpExtractionStage,
    IdpWorkflowStageRequest,
    PipelineApprovalRequest,
    PipelineApprovalState,
    PipelineKind,
    PipelineRunResponse,
    PipelineStage,
    PipelineStageRecord,
    PipelineTaskInput,
    PublishedWorkflowStage,
    SplitCase,
    StartPipelineRequest,
    document_names,
)
from repody_core.settings import get_settings
from repody_rules import Document

STAGE_REQUIRED_MODULE: dict[str, ModuleId] = {
    "idp_documents": "idp",
    "published_idp_workflow": "idp",
    "fraud_pre_check": "fraud",
    "fraud_post_verify": "fraud",
    "fraud_scan": "fraud",
}
log = structlog.get_logger(__name__)
MAX_INVOICES = 50  # in one file that is split; a person looks at more
SPLIT = "split"  # the outcome of a file whose invoices each got their own case


async def _validate_stages(
    store: CoreStore,
    case: CaseResponse,
    stages: list[PipelineStage],
    state: EntitlementState,
) -> None:
    source_ids = {artifact.id for artifact in case.artifacts if artifact.is_current_source}
    for stage in stages:
        required = STAGE_REQUIRED_MODULE.get(stage.kind)
        if required is not None and not state.has_module(required):
            raise ForbiddenError(
                f"Module '{required}' is not enabled and licensed for this installation."
            )
        if isinstance(stage, IdpExtractionStage):
            if any(entry.artifact_id not in source_ids for entry in stage.documents):
                raise CoreError(
                    422, "Each extraction must reference a source document on this case."
                )
            validate_documents_stage(stage)
        if isinstance(stage, FourEyesGateStage) and stage.approval_id:
            approval = await store.get_approval(stage.approval_id)
            if (
                approval is None
                or approval.case_id != case.id
                or approval.stage_name != stage.stage_name
            ):
                raise NotFoundError("Approval was not found for this case and stage.")
    if not source_ids and any(isinstance(stage, FraudPreCheckStage) for stage in stages):
        raise CoreError(422, "Fraud pre-check requires a source document.")
    if not source_ids and any(
        isinstance(stage, (FraudScanStage, FraudPostVerifyStage)) for stage in stages
    ):
        raise CoreError(422, "Fraud inspection requires a source document.")


async def start_pipeline(
    store: CoreStore,
    dispatcher: PipelineDispatcher,
    entitlements: EntitlementProvider,
    *,
    case_id: str,
    actor_sub: str,
    account_id: str | None,
    request: StartPipelineRequest,
    is_platform_admin: bool = False,
) -> PipelineRunResponse:
    run, task_input = await prepare_pipeline(
        store,
        entitlements,
        case_id=case_id,
        actor_sub=actor_sub,
        account_id=account_id,
        request=request,
        is_platform_admin=is_platform_admin,
    )
    return await dispatch_prepared_pipeline(store, dispatcher, run, task_input)


def _assert_client_source_uploads(
    case: CaseResponse, stages: list[PipelineStage], *, is_platform_admin: bool
) -> None:
    if is_platform_admin or not any(stage.kind in STAGE_REQUIRED_MODULE for stage in stages):
        return
    if any(
        artifact.kind == "source_document"
        and (artifact.module != "core" or not artifact.storage_key.startswith(f"cases/{case.id}/"))
        for artifact in case.artifacts
    ):
        raise ForbiddenError("Client pipeline sources must be uploaded to this case.")


async def _resolve_requested_stages(
    store: CoreStore,
    request: StartPipelineRequest,
    *,
    account_id: str | None,
    state: EntitlementState,
) -> list[PipelineStage]:
    stages: list[PipelineStage] = []
    for requested in request.stages:
        if isinstance(requested, IdpWorkflowStageRequest):
            if not state.has_module("idp"):
                raise ForbiddenError(
                    "Module 'idp' is not enabled and licensed for this installation."
                )
            stages.append(await resolve_workflow_stage(store, requested, account=account_id))
        else:
            stages.append(requested)
    return stages


async def prepare_pipeline(
    store: CoreStore,
    entitlements: EntitlementProvider,
    *,
    case_id: str,
    actor_sub: str,
    account_id: str | None,
    request: StartPipelineRequest,
    kind: PipelineKind = "pipeline",
    submission: SubmissionIdentity | None = None,
    is_platform_admin: bool = False,
    record_case_created_audit: bool = False,
    case_artifact_count: int = 0,
) -> tuple[PipelineRunResponse, PipelineTaskInput]:
    """Validate and commit a pipeline before publishing work that reads it."""
    case = await store.get_case(case_id, account=account_id)
    if case is None:
        raise NotFoundError(f"Case {case_id} was not found.")

    state = entitlements.current()
    stages = await _resolve_requested_stages(
        store, request, account_id=case.account_id, state=state
    )
    await _validate_stages(store, case, stages, state)
    _assert_client_source_uploads(case, stages, is_platform_admin=is_platform_admin)

    settings = get_settings()
    has_fraud_stage = any(
        isinstance(stage, (FraudPreCheckStage, FraudPostVerifyStage, FraudScanStage))
        for stage in stages
    )
    case_ref = CaseRef(
        case_id=case.id,
        account_id=case.account_id,
        external_ref=case.external_ref,
        input_payload=case.input_payload,
        artifacts=[
            ArtifactRef(
                artifact_id=a.id,
                module=a.module,
                kind=a.kind,
                storage_key=a.storage_key,
                bucket=a.bucket,
                sha256=a.sha256,
                mime_type=a.mime_type,
                byte_size=a.byte_size,
                source_artifact_id=a.source_artifact_id,
                page=a.page,
            )
            for a in case.artifacts
            if a.is_current_source
        ],
    )
    page_limits = (
        {
            artifact.id: _page_limit(artifact, settings.credit_page_limit)
            for artifact in case.artifacts
            if artifact.is_current_source
        }
        if settings.credits_enforced and case.account_id is not None
        else {}
    )
    credit_holds = _credit_holds(stages, page_limits) if page_limits else {}
    pipeline_id = new_id("pipe")
    task_input = PipelineTaskInput(
        pipeline_run_id=pipeline_id,
        case=case_ref,
        stages=stages,
        approval_sla_hours=settings.approval_sla_hours,
        idp_page_limit=settings.credit_page_limit if credit_holds else None,
        idp_document_page_limits=page_limits if credit_holds else {},
    )
    check_task_payload(task_input)
    run = await store.create_pipeline_run(
        pipeline_id=pipeline_id,
        case_id=case.id,
        stages=[stage.model_dump(mode="json") for stage in stages],
        actor_sub=actor_sub,
        account_id=case.account_id,
        dispatch_input=task_input,
        kind=kind,
        submission=submission,
        fraud_hourly_limit=settings.fraud_scans_per_hour
        if has_fraud_stage and not is_platform_admin
        else 0,
        credit_holds=credit_holds,
        record_case_created_audit=record_case_created_audit,
        case_artifact_count=case_artifact_count,
    )
    return run, task_input


def _page_limit(artifact: ArtifactResponse, limit: int) -> int:
    """The pages IDP may read in a document: its own pages, up to the installation's limit."""
    if artifact.mime_type.startswith("image/"):
        return 1
    return min(artifact.page_count or limit, limit)


def _credit_holds(stages: list[PipelineStage], page_limits: dict[str, int]) -> dict[int, int]:
    return {
        position: sum(page_limits[document.artifact_id] for document in stage.documents)
        for position, stage in enumerate(stages)
        if isinstance(stage, IdpExtractionStage)
    }


async def dispatch_prepared_pipeline(
    store: CoreStore,
    dispatcher: PipelineDispatcher,
    run: PipelineRunResponse,
    task_input: PipelineTaskInput,
) -> PipelineRunResponse:
    try:
        hatchet_run_id = await dispatcher.dispatch_pipeline(task_input)
    except Exception:  # the run stays queued; the recovery cron dispatches it
        log.warning("pipeline_dispatch_deferred", pipeline_id=run.id, exc_info=True)
        return run
    if hatchet_run_id:
        return await acknowledge_dispatch(store, dispatcher, run.id, hatchet_run_id)
    return run


async def acknowledge_dispatch(
    store: CoreStore, dispatcher: PipelineDispatcher, pipeline_id: str, hatchet_run_id: str
) -> PipelineRunResponse:
    """Record the winning dispatch and cancel late, duplicate, or deleted-case Hatchet runs."""
    try:
        run = await store.set_pipeline_hatchet_run(
            pipeline_id=pipeline_id, hatchet_run_id=hatchet_run_id
        )
    except NotFoundError:
        await _signal_cancellation(dispatcher, pipeline_id, hatchet_run_id)
        raise
    if run.status == "cancelled" or run.hatchet_run_id != hatchet_run_id:
        await _signal_cancellation(dispatcher, pipeline_id, hatchet_run_id)
    return run


async def get_pipeline(
    store: CoreStore,
    *,
    pipeline_id: str,
    account_id: str | None,
) -> PipelineRunResponse:
    """Fetch a pipeline run scoped to ``account_id`` (or raise 404)."""
    run = await store.get_pipeline_run(pipeline_id, account=account_id)
    if run is None:
        raise NotFoundError(f"Pipeline {pipeline_id} was not found.")
    return run


async def list_case_pipelines(
    store: CoreStore,
    *,
    case_id: str,
    account_id: str | None,
    limit: int = 100,
    offset: int = 0,
) -> list[PipelineRunResponse]:
    """List pipeline runs attached to a case scoped to ``account_id``."""
    case = await store.get_case(case_id, account=account_id)
    if case is None:
        raise NotFoundError(f"Case {case_id} was not found.")
    return await store.list_case_pipelines(case_id, account=account_id, limit=limit, offset=offset)


async def cancel_pipeline(
    store: CoreStore,
    dispatcher: PipelineDispatcher,
    *,
    pipeline_id: str,
    actor_sub: str,
    account_id: str | None,
    can_check: bool = True,
) -> PipelineRunResponse:
    """Cancel an active pipeline run in Core and signal Hatchet."""
    run = await store.cancel_pipeline_run(
        pipeline_id, account=account_id, actor_sub=actor_sub, can_check=can_check
    )
    if run.hatchet_run_id:
        await _signal_cancellation(dispatcher, pipeline_id, run.hatchet_run_id)
    return run


async def _signal_cancellation(
    dispatcher: PipelineDispatcher, pipeline_id: str, hatchet_run_id: str
) -> None:
    try:
        await dispatcher.cancel_pipeline(hatchet_run_id)
    except Exception:  # the run is already cancelled in Core
        log.warning(
            "hatchet_pipeline_cancel_failed",
            pipeline_id=pipeline_id,
            hatchet_run_id=hatchet_run_id,
            exc_info=True,
        )


async def execute_pipeline_stages(
    task_input: PipelineTaskInput,
    *,
    invoker: StageInvoker,
    wait_for_approval: Callable[[PipelineApprovalRequest], Awaitable[PipelineApprovalState]],
    record_stage: Callable[[PipelineStageRecord], Awaitable[None]],
    begin_extraction: Callable[[int], Awaitable[bool]],
    finalize_idp_stage: Callable[[FinalizeIdpStageInput], Awaitable[FinalizeIdpStageOutput]],
) -> dict[str, Any]:
    """Run the stages in order; every step that reads or writes state is a child task."""
    case = task_input.case
    pipeline_id = task_input.pipeline_run_id
    initial_fields = case.input_payload.get("extracted_data")
    extracted_data: dict[str, Any] = initial_fields if isinstance(initial_fields, dict) else {}
    artifacts = [artifact for artifact in case.artifacts if artifact.kind == "source_document"]
    idp_report_ids: list[str] = []
    latest_analysis_id: str | None = None
    inspected_by_type: dict[str, tuple[list[FraudInspectFileOutput], int, str]] = {}
    reviewed_analyses: set[str] = set()

    def finish(status: str) -> dict[str, Any]:
        return {"case_id": case.case_id, "pipeline_run_id": pipeline_id, "status": status}

    async def review(position: int, stage: FourEyesGateStage) -> PipelineApprovalState:
        if stage.approval_id is not None:
            # Already queued tasks may predate StartPipelineRequest validation.
            if position != 0:
                return PipelineApprovalState(status="invalid")
            request = PipelineApprovalRequest(
                approval_id=stage.approval_id,
                case_id=case.case_id,
                account_id=case.account_id,
                stage_name=stage.stage_name,
            )
            return await wait_for_approval(request)
        initial_payload = {
            key: value
            for key, value in case.input_payload.items()
            if key not in REVIEW_EVIDENCE_FIELDS
        }
        if extracted_data:
            initial_payload["extracted_data"] = extracted_data
        if latest_analysis_id is not None:
            initial_payload["fraud_analysis_id"] = latest_analysis_id
        if idp_report_ids:
            initial_payload["idp_report_ids"] = list(idp_report_ids)
        return await wait_for_approval(
            PipelineApprovalRequest(
                approval_id=f"{pipeline_id}:review:{position}",
                case_id=case.case_id,
                account_id=case.account_id,
                stage_name=stage.stage_name,
                initial_payload=initial_payload,
            )
        )

    for position, stage in enumerate(task_input.stages):
        gate: FourEyesGateStage | None = None
        stage_id = f"{pipeline_id}:{position}"
        if isinstance(stage, (FraudPreCheckStage, FraudPostVerifyStage, FraudScanStage)):
            # Reuse an earlier source inspection in this run only when the document type matches.
            doc_type_key = stage.document_type.strip().lower() or "generic"
            cached = inspected_by_type.get(doc_type_key)
            reused_from: tuple[int, str] | None = None
            if cached is None:
                ordered = await inspect_sources(
                    artifacts, case.account_id, stage.document_type, invoker, stage_id=stage_id
                )
                inspected_by_type[doc_type_key] = (ordered, position, stage.kind)
            else:
                ordered, source_index, source_kind = cached
                reused_from = (source_index, source_kind)
            record = fraud_stage_record(
                case=case,
                artifacts=artifacts,
                stage=stage,
                pipeline_id=pipeline_id,
                stage_index=position,
                ordered=ordered,
                reused_from=reused_from,
            )
            await record_stage(record)
            latest_analysis_id = record.analysis_id
            if record.requires_four_eyes and record.analysis_id not in reviewed_analyses:
                gate = FourEyesGateStage(stage_name=stage.kind)
                if record.analysis_id is not None:
                    reviewed_analyses.add(record.analysis_id)
        elif isinstance(stage, (IdpDocumentsStage, PublishedWorkflowStage)):
            if task_input.idp_page_limit is not None and not await begin_extraction(position):
                return finish("cancelled")
            later_stages = task_input.stages[position + 1 :]
            always_approve = isinstance(stage, PublishedWorkflowStage) and stage.always_approve
            try:
                extractions = await _run_idp_extractions(
                    task_input, stage, artifacts, invoker, stage_id=stage_id
                )
            except (DocumentsRefusedError, IncompleteExtractionError) as failure:
                # Settle the successful documents before failing the stage.
                await record_stage(
                    PipelineStageRecord(
                        pipeline_id=pipeline_id,
                        case_id=case.case_id,
                        account_id=case.account_id,
                        stage_index=position,
                        stage_kind=stage.kind,
                        status="failed",
                        output={
                            "error": failure.detail,
                            "pages_processed": failure.pages_processed,
                        },
                        metered_pages=failure.pages_processed,
                    )
                )
                raise
            finalized = await finalize_idp_stage(
                FinalizeIdpStageInput(
                    pipeline_id=pipeline_id,
                    case_id=case.case_id,
                    account_id=case.account_id,
                    stage_index=position,
                    stage=stage,
                    extraction_results=extractions,
                    carry_fields=always_approve
                    or any(
                        isinstance(s, (FraudPostVerifyStage, FraudScanStage, FourEyesGateStage))
                        for s in later_stages
                    ),
                )
            )
            idp_report_ids.extend(finalized.generated_artifact_ids)
            if finalized.status == "failed":
                return finish("rejected")
            if finalized.status == SPLIT:
                return finish("completed")
            if finalized.extracted_data is not None:
                extracted_data = finalized.extracted_data
            later_gate = any(isinstance(s, FourEyesGateStage) for s in later_stages)
            if not later_gate:
                if finalized.requires_four_eyes:
                    gate = FourEyesGateStage(stage_name="idp_review")
                elif always_approve:
                    gate = FourEyesGateStage()
        else:
            gate = stage

        if gate is not None:
            decision = await review(position, gate)
            if decision.status != "approved":
                return finish(decision.status)
            if decision.payload_snapshot is not None:
                case = case.model_copy(update={"input_payload": decision.payload_snapshot})
                reviewed_fields = decision.payload_snapshot.get("extracted_data")
                if isinstance(reviewed_fields, dict):
                    extracted_data = reviewed_fields

    return finish("completed")


def check_task_payload(payload: BaseModel) -> None:
    """Measure the entire UTF-8 envelope, including metadata and nested documents."""
    if len(payload.model_dump_json().encode()) > MAX_TASK_PAYLOAD_BYTES:
        subject = (
            "The complete pipeline input"
            if isinstance(payload, PipelineTaskInput)
            else "The message"
        )
        raise CoreError(422, f"{subject} exceeds the 256 KiB task payload limit.")


async def _run_idp_extractions(
    task_input: PipelineTaskInput,
    stage: IdpDocumentsStage | PublishedWorkflowStage,
    artifacts: list[ArtifactRef],
    invoker: StageInvoker,
    *,
    stage_id: str,
) -> list[IdpExtractDocumentOutput]:
    case = task_input.case
    by_id = {artifact.artifact_id: artifact for artifact in artifacts}
    limit = task_input.idp_page_limit
    inputs = [
        IdpExtractDocumentInput(
            account_id=case.account_id,
            source=(source := by_id[entry.artifact_id]),
            template=entry.template,
            page_limit=task_input.idp_document_page_limits.get(
                source.artifact_id,
                None if limit is None else 1 if source.mime_type.startswith("image/") else limit,
            ),
            locale=stage.locale,
        )
        for entry in stage.documents
    ]
    return await invoker.extract_documents(inputs, stage_id=stage_id)


async def _read_stage_reports_and_rules(
    payload: FinalizeIdpStageInput,
    reports: list[ArtifactRef],
    *,
    storage: CaseArtifactStorage,
    received_at: datetime,
    initial_status: str,
    output: dict[str, Any],
) -> tuple[str, dict[str, Any], dict[str, IdpDocumentContext]]:
    stage = payload.stage
    extracted: dict[str, Any] = {}
    contexts: dict[str, IdpDocumentContext] = {}
    rule_documents: list[Document] = []
    readings: list[IdpDocumentExtraction] = []
    unconfirmed: list[tuple[str, str]] = []
    for key, entry, ref in zip(document_names(stage), stage.documents, reports, strict=True):
        report = await read_extraction_report(storage, ref)
        readings.append(report)
        document_type = entry.template.document_type
        extracted[key] = report.fields
        contexts[key] = IdpDocumentContext(
            document_type=document_type or None,
            locale=stage.locale,
            unconfirmed_fields=report.unconfirmed,
        )
        if stage.rules:
            rule_documents.append(
                Document(id=entry.artifact_id, document_type=document_type, data=report.fields)
            )
            # Values read on another kind of document, or across several invoices, can be printed
            # and still mean nothing.
            misread = report.meta.other_kind or report.meta.invoice_count
            doubtful = report.fields if misread else report.unconfirmed
            unconfirmed += ((document_type, key) for key in doubtful)
    status = initial_status
    counts: dict[str, int] = {}
    if stage.rules:
        outcome, counts, rule_report = await evaluate_document_rules(
            stage,
            rule_documents,
            storage,
            case_id=payload.case_id,
            received_at=received_at,
            unconfirmed=unconfirmed,
        )
        output.update(rule_counts=counts, rule_report=rule_report.model_dump(mode="json"))
        reports.append(rule_report)
        if outcome != "passed":
            status = outcome
    output[REVIEW_REASONS] = [reason.model_dump() for reason in reading_reasons(readings, counts)]
    return status, extracted, contexts


def _validate_idp_reports(
    stage: IdpDocumentsStage | PublishedWorkflowStage,
    results: list[IdpExtractDocumentOutput],
) -> list[dict[str, Any]]:
    documents: list[dict[str, Any]] = []
    for entry, result in zip(stage.documents, results, strict=True):
        result.validate_source(entry.artifact_id)
        documents.append({"template_id": entry.template.id, **result.model_dump(mode="json")})
    return documents


async def certain_invoice_starts(
    payload: FinalizeIdpStageInput, *, storage: CaseArtifactStorage
) -> list[int]:
    """The first page of each invoice, when the case is one file of several that can be cut.

    Empty for a workflow of several documents, and for the test of a draft."""
    if not isinstance(payload.stage, PublishedWorkflowStage) or len(payload.stage.documents) != 1:
        return []
    meta = (await read_extraction_report(storage, payload.extraction_results[0].report)).meta
    whole = meta.error is None and meta.pages_sent == meta.pages_rendered
    return meta.invoice_starts if whole and len(meta.invoice_starts) <= MAX_INVOICES else []


def build_split_record(
    payload: FinalizeIdpStageInput, split: list[SplitCase]
) -> tuple[PipelineStageRecord, FinalizeIdpStageOutput]:
    """The stage of a file cut into cases. Its values mix invoices, so none is kept, and its pages
    are charged where they are read again."""
    record = PipelineStageRecord(
        pipeline_id=payload.pipeline_id,
        case_id=payload.case_id,
        account_id=payload.account_id,
        stage_index=payload.stage_index,
        stage_kind=payload.stage.kind,
        status="passed",
        output={"split_into": [part.model_dump() for part in split]},
    )
    return record, FinalizeIdpStageOutput(status=SPLIT, requires_four_eyes=False)


async def build_idp_stage_record(
    payload: FinalizeIdpStageInput,
    *,
    storage: CaseArtifactStorage,
    received_at: datetime,
) -> tuple[PipelineStageRecord, FinalizeIdpStageOutput]:
    """Read IDP reports from S3, evaluate Core rules, and build the durable stage record.

    ``received_at``: when the case was created, the day a rule reads as ``today``."""
    stage = payload.stage
    results = payload.extraction_results
    documents = _validate_idp_reports(stage, results)
    reports = [result.report for result in results]
    pages_processed = sum(result.pages_processed for result in results)
    output: dict[str, Any] = {
        "documents": documents,
        "pages_processed": pages_processed,
    }
    initial_status = "warning" if any(item.requires_review for item in results) else "passed"
    status, extracted, contexts = await _read_stage_reports_and_rules(
        payload,
        reports,
        storage=storage,
        received_at=received_at,
        initial_status=initial_status,
        output=output,
    )
    handoff_fields = extracted if payload.carry_fields or status == "warning" else None
    record = PipelineStageRecord(
        pipeline_id=payload.pipeline_id,
        case_id=payload.case_id,
        account_id=payload.account_id,
        stage_index=payload.stage_index,
        stage_kind=stage.kind,
        status=status,
        requires_four_eyes=status == "warning",
        output=output,
        generated_artifacts=reports,
        metered_pages=pages_processed,
        case_contents=read_case_contents(extracted),
    )
    summary = FinalizeIdpStageOutput(
        status=status,
        requires_four_eyes=status == "warning",
        generated_artifact_ids=[ref.artifact_id for ref in reports],
        extracted_data=handoff_fields,
        document_context=contexts if handoff_fields is not None else {},
    )
    check_task_payload(summary)
    return record, summary
