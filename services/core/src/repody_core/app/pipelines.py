"""Multi-module durable pipeline use cases and stage orchestration."""

import hashlib
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from repody_common.contracts import (
    CONTRACT_VERSION,
    MAX_TASK_PAYLOAD_BYTES,
    ArtifactRef,
    CaseRef,
    FraudFinding,
    FraudInspectFileInput,
    FraudInspectFileOutput,
    FraudSeverity,
    IdpCappedExtractDocumentInput,
    IdpDocumentContext,
    IdpExtractDocumentInput,
    IdpExtractDocumentOutput,
)
from repody_common.document_templates import field_key
from repody_common.entitlements import EntitlementState, ModuleId
from repody_common.ids import new_id
from repody_common.ports import EntitlementProvider
from repody_core.app.document_rules import (
    evaluate_document_rules,
    read_extraction_report,
    validate_documents_stage,
)
from repody_core.app.ports import CaseArtifactStorage, CoreStore, PipelineDispatcher, StageInvoker
from repody_core.app.workflows import resolve_workflow_stage
from repody_core.domain.errors import ConflictError, CoreError, ForbiddenError, NotFoundError
from repody_core.schemas.cases import CaseResponse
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
    StartPipelineRequest,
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
_SEVERITY_RANK: dict[FraudSeverity, int] = {
    "clean": 0,
    "low": 1,
    "medium": 2,
    "high": 3,
    "critical": 4,
}
log = structlog.get_logger(__name__)


async def _validate_stages(
    store: CoreStore,
    case: CaseResponse,
    stages: list[PipelineStage],
    state: EntitlementState,
) -> None:
    source_ids = {artifact.id for artifact in case.artifacts if artifact.kind == "source_document"}
    approval_ids: set[str] = set()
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
            if stage.approval_id in approval_ids:
                raise ConflictError("Each pipeline gate needs its own approval.")
            approval_ids.add(stage.approval_id)
    if not source_ids and any(isinstance(stage, FraudPreCheckStage) for stage in stages):
        raise CoreError(422, "Fraud pre-check requires a source document.")
    if not source_ids and any(
        isinstance(stage, (FraudScanStage, FraudPostVerifyStage)) for stage in stages
    ):
        raise CoreError(422, "Fraud inspection requires a source document.")


async def find_pipeline_submission(
    store: CoreStore, *, kind: PipelineKind, account: str | None, idempotency_key: str | None
) -> PipelineRunResponse | None:
    """Lock-free fast-path lookup for an already-committed idempotent submission."""
    if idempotency_key is None:
        return None
    return await store.find_pipeline_by_idempotency_key(
        kind=kind, account=account, idempotency_key=idempotency_key
    )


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
    idempotency_key: str | None = None,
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
    if (
        has_fraud_stage
        and case.account_id is not None
        and not is_platform_admin
        and settings.fraud_scans_per_hour > 0
    ):
        recent_count = await store.count_recent_fraud_scans(
            account=case.account_id,
            since=datetime.now(UTC) - timedelta(hours=1),
        )
        if recent_count >= settings.fraud_scans_per_hour:
            raise CoreError(429, "Hourly fraud scan limit reached for this account.")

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
            if a.kind == "source_document"
        ],
    )
    credit_holds = (
        _estimate_credit_holds(stages, case_ref, settings.credit_page_limit)
        if settings.credits_enforced and case.account_id is not None
        else {}
    )
    pipeline_id = new_id("pipe")
    task_input = PipelineTaskInput(
        pipeline_run_id=pipeline_id,
        case=case_ref,
        stages=stages,
        idp_page_limit=settings.credit_page_limit if credit_holds else None,
    )
    if len(task_input.model_dump_json().encode()) > MAX_TASK_PAYLOAD_BYTES:
        raise CoreError(422, "The complete pipeline input exceeds the 256 KiB task payload limit.")
    run = await store.create_pipeline_run(
        pipeline_id=pipeline_id,
        case_id=case.id,
        stages=[stage.model_dump(mode="json") for stage in stages],
        actor_sub=actor_sub,
        account_id=case.account_id,
        dispatch_input=task_input,
        kind=kind,
        idempotency_key=idempotency_key,
        credit_holds=credit_holds,
        record_case_created_audit=record_case_created_audit,
        case_artifact_count=case_artifact_count,
    )
    return run, task_input


def _estimate_credit_holds(
    stages: list[PipelineStage], case: CaseRef, page_limit: int
) -> dict[int, int]:
    mime_by_id = {artifact.artifact_id: artifact.mime_type for artifact in case.artifacts}
    return {
        position: sum(
            1 if mime_by_id[document.artifact_id].startswith("image/") else page_limit
            for document in stage.documents
        )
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
    except Exception:
        log.warning("pipeline_dispatch_deferred", pipeline_id=run.id)
        return run
    if hatchet_run_id:
        return await acknowledge_dispatch(store, dispatcher, run.id, hatchet_run_id)
    return run


async def acknowledge_dispatch(
    store: CoreStore, dispatcher: PipelineDispatcher, pipeline_id: str, hatchet_run_id: str
) -> PipelineRunResponse:
    """Record the winning dispatch and cancel late or duplicate Hatchet runs."""
    run = await store.set_pipeline_hatchet_run(
        pipeline_id=pipeline_id, hatchet_run_id=hatchet_run_id
    )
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
) -> PipelineRunResponse:
    """Cancel an active pipeline run in Core and signal Hatchet."""
    run = await store.cancel_pipeline_run(pipeline_id, account=account_id, actor_sub=actor_sub)
    if run.hatchet_run_id:
        await _signal_cancellation(dispatcher, pipeline_id, run.hatchet_run_id)
    return run


async def _signal_cancellation(
    dispatcher: PipelineDispatcher, pipeline_id: str, hatchet_run_id: str
) -> None:
    try:
        await dispatcher.cancel_pipeline(hatchet_run_id)
    except Exception:
        log.warning(
            "hatchet_pipeline_cancel_failed", pipeline_id=pipeline_id, hatchet_run_id=hatchet_run_id
        )


async def execute_pipeline_stages(
    task_input: PipelineTaskInput,
    *,
    invoker: StageInvoker,
    wait_for_approval: Callable[[PipelineApprovalRequest], Awaitable[PipelineApprovalState]],
    on_stage_result: Callable[[PipelineStageRecord], Awaitable[None]] | None = None,
    begin_extraction: Callable[[int], Awaitable[bool]] | None = None,
    finalize_idp_stage: Callable[[FinalizeIdpStageInput], Awaitable[FinalizeIdpStageOutput]]
    | None = None,
    storage: CaseArtifactStorage | None = None,
) -> dict[str, Any]:
    """Execute ordered cross-module pipeline stages using child tasks and HITL waits."""
    case = task_input.case
    initial_fields = case.input_payload.get("extracted_data")
    extracted_data: dict[str, Any] = initial_fields if isinstance(initial_fields, dict) else {}
    artifacts = [artifact for artifact in case.artifacts if artifact.kind == "source_document"]
    idp_report_ids: list[str] = []
    inspected_files: dict[str, FraudInspectFileOutput] = {}

    async def persist_stage(record: PipelineStageRecord) -> None:
        if on_stage_result is not None and task_input.pipeline_run_id is not None:
            await on_stage_result(record)

    def finish(status: str) -> dict[str, Any]:
        return {
            "case_id": case.case_id,
            "pipeline_run_id": task_input.pipeline_run_id,
            "status": status,
        }

    async def review(
        position: int, stage: FourEyesGateStage, fraud_analysis_id: str | None = None
    ) -> PipelineApprovalState:
        approval_id = stage.approval_id
        initial_payload = None
        if approval_id is None:
            if task_input.pipeline_run_id is None:
                return PipelineApprovalState(status="invalid")
            approval_id = f"{task_input.pipeline_run_id}:review:{position}"
            initial_payload = dict(case.input_payload)
            if extracted_data:
                initial_payload["extracted_data"] = extracted_data
            if fraud_analysis_id is not None:
                initial_payload["fraud_analysis_id"] = fraud_analysis_id
            if idp_report_ids:
                initial_payload["idp_report_ids"] = list(idp_report_ids)
        return await wait_for_approval(
            PipelineApprovalRequest(
                approval_id=approval_id,
                case_id=case.case_id,
                stage_name=stage.stage_name,
                initial_payload=initial_payload,
            )
        )

    stages = task_input.stages
    if not stages and task_input.approval_id:
        decision = await wait_for_approval(
            PipelineApprovalRequest(approval_id=task_input.approval_id, case_id=case.case_id)
        )
        return finish("completed" if decision.status == "approved" else decision.status)

    reviewed_analyses: set[str] = set()
    for position, stage in enumerate(stages):
        gate = None
        fraud_analysis_id = None
        stage_id = (
            f"{task_input.pipeline_run_id}:{position}" if task_input.pipeline_run_id else None
        )
        if isinstance(stage, (FraudPreCheckStage, FraudPostVerifyStage, FraudScanStage)):
            record = await _run_fraud_stage(
                case=case,
                artifacts=artifacts,
                stage=stage,
                pipeline_id=task_input.pipeline_run_id or "",
                stage_index=position,
                stage_id=stage_id,
                invoker=invoker,
                inspected_files=inspected_files,
            )
            await persist_stage(record)
            if record.requires_four_eyes and record.analysis_id not in reviewed_analyses:
                gate = FourEyesGateStage(stage_name=stage.kind)
                fraud_analysis_id = record.analysis_id
        elif isinstance(stage, (IdpDocumentsStage, PublishedWorkflowStage)):
            if task_input.idp_page_limit is not None:
                if begin_extraction is None:
                    raise RuntimeError("A capped extraction needs a Core credit reservation.")
                if not await begin_extraction(position):
                    return finish("cancelled")
            later_stages = stages[position + 1 :]
            carry_fields = any(
                isinstance(step, (FraudPostVerifyStage, FraudScanStage, FourEyesGateStage))
                for step in later_stages
            )
            extraction_results = await _run_idp_extractions(
                task_input,
                stage,
                artifacts,
                invoker,
                stage_id=stage_id,
            )
            finalize_input = FinalizeIdpStageInput(
                pipeline_id=task_input.pipeline_run_id or "",
                case_id=case.case_id,
                account_id=case.account_id,
                stage_index=position,
                stage=stage,
                extraction_results=extraction_results,
                carry_fields=carry_fields,
            )
            if finalize_idp_stage is not None:
                finalized = await finalize_idp_stage(finalize_input)
            else:
                record, finalized = await build_idp_stage_record(finalize_input, storage=storage)
                await persist_stage(record)
            idp_report_ids.extend(finalized.generated_artifact_ids)
            if finalized.status == "failed":
                return finish("rejected")
            if finalized.extracted_data is not None:
                extracted_data = finalized.extracted_data
            later_gate = any(isinstance(s, FourEyesGateStage) for s in later_stages)
            if finalized.requires_four_eyes and not later_gate:
                gate = FourEyesGateStage(stage_name="idp_review")
        elif isinstance(stage, FourEyesGateStage):
            gate = stage

        if gate is not None:
            if fraud_analysis_id is not None:
                reviewed_analyses.add(fraud_analysis_id)
            decision = await review(position, gate, fraud_analysis_id)
            if decision.status != "approved":
                return finish(decision.status)
            if decision.payload_snapshot is not None:
                case = case.model_copy(update={"input_payload": decision.payload_snapshot})
                reviewed_fields = decision.payload_snapshot.get("extracted_data")
                if isinstance(reviewed_fields, dict):
                    extracted_data = reviewed_fields

    return finish("completed")


def _fraud_analysis_id(
    account_id: str | None, policy_version: str, artifacts: list[ArtifactRef]
) -> str:
    files = sorted(f"{ref.artifact_id}:{ref.sha256.lower()}" for ref in artifacts)
    key = "\n".join([policy_version, account_id or "", *files])
    return "frd_" + hashlib.sha256(key.encode()).hexdigest()[:40]


async def _run_fraud_stage(
    *,
    case: CaseRef,
    artifacts: list[ArtifactRef],
    stage: FraudPreCheckStage | FraudPostVerifyStage | FraudScanStage,
    pipeline_id: str,
    stage_index: int,
    stage_id: str | None,
    invoker: StageInvoker,
    inspected_files: dict[str, FraudInspectFileOutput],
) -> PipelineStageRecord:
    """Fan out ``fraud.inspect_file.v1`` for uncached files and merge into one stage record."""
    uncached = [ref for ref in artifacts if ref.artifact_id not in inspected_files]
    if uncached:
        batch = await invoker.inspect_files(
            [
                FraudInspectFileInput(
                    account_id=case.account_id,
                    source=ref,
                    document_type=stage.document_type,
                )
                for ref in uncached
            ],
            stage_id=stage_id,
        )
        for item in batch:
            inspected_files[item.source_artifact_id] = item

    ordered = [
        inspected_files[ref.artifact_id] for ref in artifacts if ref.artifact_id in inspected_files
    ]
    policy_version = ordered[0].policy_version if ordered else "unknown"
    resolved_doc_type = ordered[0].document_type if ordered else stage.document_type
    analysis_id = _fraud_analysis_id(case.account_id, policy_version, artifacts)

    findings: list[FraudFinding] = []
    previews: list[ArtifactRef] = []
    review_codes: set[str] = set()
    severity: FraudSeverity = "clean"
    risk_score = 0
    requires_four_eyes = False
    incomplete_coverage = False

    for item in ordered:
        findings.extend(item.findings)
        previews.extend(item.previews)
        review_codes.update(item.review_codes)
        if _SEVERITY_RANK[item.severity] > _SEVERITY_RANK[severity]:
            severity = item.severity
        risk_score = max(risk_score, item.risk_score)
        requires_four_eyes = requires_four_eyes or item.requires_review
        incomplete_coverage = incomplete_coverage or item.incomplete_page_coverage

    decision_band = "four_eyes_review" if requires_four_eyes else "auto_pass"
    score_breakdown = {
        "policy_version": policy_version,
        "document_type": resolved_doc_type,
        "decision_band": decision_band,
        "review_codes": sorted(review_codes),
        "final_score": risk_score,
    }
    output: dict[str, Any] = {
        "contract_version": CONTRACT_VERSION,
        "analysis_id": analysis_id,
        "risk_score": risk_score,
        "severity": severity,
        "short_circuit_recommended": False,
        "requires_four_eyes": requires_four_eyes,
        "incomplete_page_coverage": incomplete_coverage,
        "document_type": resolved_doc_type,
        "policy_version": policy_version,
        "decision_band": decision_band,
        "score_breakdown": score_breakdown,
        "source_filenames": [ref.storage_key.rsplit("/", 1)[-1] for ref in artifacts],
        "findings": [f.model_dump(mode="json") for f in findings],
        "generated_artifacts": [p.model_dump(mode="json") for p in previews],
    }
    return PipelineStageRecord(
        pipeline_id=pipeline_id,
        case_id=case.case_id,
        account_id=case.account_id,
        stage_index=stage_index,
        stage_kind=stage.kind,
        analysis_id=analysis_id,
        risk_score=risk_score,
        severity=severity,
        requires_four_eyes=requires_four_eyes,
        short_circuit_recommended=False,
        output=output,
        generated_artifacts=previews,
    )


def _check_extracted_fields_size(
    fields: dict[str, Any], contexts: dict[str, IdpDocumentContext]
) -> None:
    handoff = json.dumps(
        {
            "fields": fields,
            "context": {key: value.model_dump(mode="json") for key, value in contexts.items()},
        }
    ).encode()
    if len(handoff) > MAX_TASK_PAYLOAD_BYTES:
        raise CoreError(422, "The extracted fields exceed the 256 KiB task payload limit.")


async def _run_idp_extractions(
    task_input: PipelineTaskInput,
    stage: IdpDocumentsStage | PublishedWorkflowStage,
    artifacts: list[ArtifactRef],
    invoker: StageInvoker,
    *,
    stage_id: str | None,
) -> list[IdpExtractDocumentOutput]:
    case = task_input.case
    by_id = {artifact.artifact_id: artifact for artifact in artifacts}
    inputs: list[IdpExtractDocumentInput] = [
        IdpExtractDocumentInput(
            account_id=case.account_id, source=by_id[entry.artifact_id], template=entry.template
        )
        for entry in stage.documents
    ]
    if task_input.idp_page_limit is not None:
        inputs = [
            IdpCappedExtractDocumentInput(
                account_id=document.account_id,
                source=document.source,
                template=document.template,
                page_limit=(
                    1
                    if document.source.mime_type.startswith("image/")
                    else task_input.idp_page_limit
                ),
            )
            for document in inputs
        ]
    return await invoker.extract_documents(inputs, stage_id=stage_id)


async def _read_stage_reports_and_rules(
    payload: FinalizeIdpStageInput,
    reports: list[ArtifactRef],
    *,
    storage: CaseArtifactStorage | None,
    initial_status: str,
    output: dict[str, Any],
) -> tuple[str, dict[str, Any], dict[str, IdpDocumentContext]]:
    stage = payload.stage
    if not (stage.rules or payload.carry_fields or initial_status == "warning"):
        return initial_status, {}, {}
    if storage is None:
        raise RuntimeError("Storage is required to read extraction reports.")

    extracted: dict[str, Any] = {}
    contexts: dict[str, IdpDocumentContext] = {}
    rule_documents: list[Document] = []
    for position, (entry, ref) in enumerate(zip(stage.documents, reports, strict=True), 1):
        report = await read_extraction_report(storage, ref)
        document_type = entry.template.document_type
        # The ordinal keeps repeated templates distinct in approvals and downstream tasks.
        name = field_key(document_type or entry.template.id) or "document"
        key = f"{name}_{position}"
        extracted[key] = report.fields
        contexts[key] = IdpDocumentContext(
            document_type=document_type or None,
            locale=stage.locale,
            second_read=report.meta.second_read,
            unconfirmed_fields=sorted(report.meta.unconfirmed),
        )
        if stage.rules:
            rule_documents.append(
                Document(id=entry.artifact_id, document_type=document_type, data=report.fields)
            )
    status = initial_status
    if stage.rules:
        outcome, counts, rule_report = await evaluate_document_rules(
            stage, rule_documents, storage, case_id=payload.case_id
        )
        output.update(rule_counts=counts, rule_report=rule_report.model_dump(mode="json"))
        reports.append(rule_report)
        if outcome != "passed":
            status = outcome
    return status, extracted, contexts


def _validate_idp_reports(
    stage: IdpDocumentsStage | PublishedWorkflowStage,
    results: list[IdpExtractDocumentOutput],
) -> list[dict[str, Any]]:
    documents: list[dict[str, Any]] = []
    for entry, result in zip(stage.documents, results, strict=True):
        if (
            result.report.source_artifact_id != entry.artifact_id
            or result.report.module != "idp"
            or result.report.kind != "json_report"
        ):
            raise ValueError("IDP returned a report for a different source.")
        documents.append({"template_id": entry.template.id, **result.model_dump(mode="json")})
    return documents


async def build_idp_stage_record(
    payload: FinalizeIdpStageInput,
    *,
    storage: CaseArtifactStorage | None,
) -> tuple[PipelineStageRecord, FinalizeIdpStageOutput]:
    """Read IDP reports from S3, evaluate Core rules, and build the durable stage record."""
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
        payload, reports, storage=storage, initial_status=initial_status, output=output
    )
    handoff_fields = extracted if payload.carry_fields or status == "warning" else None
    if handoff_fields is not None:
        _check_extracted_fields_size(handoff_fields, contexts)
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
    )
    summary = FinalizeIdpStageOutput(
        status=status,
        requires_four_eyes=status == "warning",
        generated_artifact_ids=[ref.artifact_id for ref in reports],
        extracted_data=handoff_fields,
        document_context=contexts if handoff_fields is not None else {},
    )
    return record, summary
