"""Multi-module durable pipeline use cases and stage orchestration."""

from collections.abc import Awaitable, Callable
from typing import Any

import structlog

from repody_common.contracts import (
    ArtifactRef,
    CaseRef,
    FraudPostVerifyInput,
    FraudPreCheckInput,
    IdpDocumentContext,
    IdpStageInput,
)
from repody_common.entitlements import EntitlementState, ModuleId
from repody_common.ids import new_id
from repody_common.ports import EntitlementProvider
from repody_core.app.ports import CoreStore, PipelineDispatcher, StageInvoker
from repody_core.schemas.cases import CaseResponse
from repody_core.schemas.errors import ConflictError, CoreError, ForbiddenError, NotFoundError
from repody_core.schemas.pipelines import (
    FourEyesGateStage,
    FraudPostVerifyStage,
    FraudPreCheckStage,
    IdpPipelineStage,
    PipelineApprovalRequest,
    PipelineApprovalState,
    PipelineRunResponse,
    PipelineTaskInput,
    StartPipelineRequest,
)

STAGE_REQUIRED_MODULE: dict[str, ModuleId] = {
    "idp": "idp",
    "fraud_pre_check": "fraud",
    "fraud_post_verify": "fraud",
}
log = structlog.get_logger(__name__)


async def _validate_stages(
    store: CoreStore,
    case: CaseResponse,
    request: StartPipelineRequest,
    state: EntitlementState,
) -> None:
    approval_ids: set[str] = set()
    for stage in request.stages:
        required = STAGE_REQUIRED_MODULE.get(stage.kind)
        if required is not None and not state.has_module(required):
            raise ForbiddenError(
                f"Module '{required}' is not enabled and licensed for this installation."
            )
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
    if any(
        isinstance(stage, (IdpPipelineStage, FraudPreCheckStage)) for stage in request.stages
    ) and not any(artifact.kind == "source_document" for artifact in case.artifacts):
        raise CoreError(422, "Pre-check and extraction stages require a source document.")


async def start_pipeline(
    store: CoreStore,
    dispatcher: PipelineDispatcher,
    entitlements: EntitlementProvider,
    *,
    case_id: str,
    actor_sub: str,
    account_id: str | None,
    request: StartPipelineRequest,
) -> PipelineRunResponse:
    """Validate entitlements, persist a pipeline run, and enqueue it on Hatchet."""
    case = await store.get_case(case_id, account=account_id)
    if case is None:
        raise NotFoundError(f"Case {case_id} was not found.")

    await _validate_stages(store, case, request, entitlements.current())
    if (
        account_id is not None
        and any(stage.kind in STAGE_REQUIRED_MODULE for stage in request.stages)
        and any(
            artifact.kind == "source_document"
            and (
                artifact.module != "core"
                or not artifact.storage_key.startswith(f"cases/{case.id}/")
            )
            for artifact in case.artifacts
        )
    ):
        raise ForbiddenError("Client pipeline sources must be uploaded to this case.")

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
            )
            for a in case.artifacts
        ],
    )
    pipeline_id = new_id("pipe")
    task_input = PipelineTaskInput(
        pipeline_run_id=pipeline_id,
        case=case_ref,
        stages=request.stages,
    )
    run = await store.create_pipeline_run(
        pipeline_id=pipeline_id,
        case_id=case.id,
        stages=[stage.model_dump(mode="json") for stage in request.stages],
        actor_sub=actor_sub,
        account_id=case.account_id,
        dispatch_input=task_input,
    )
    try:
        hatchet_run_id = await dispatcher.dispatch_pipeline(task_input)
    except Exception:
        log.warning("pipeline_dispatch_deferred", pipeline_id=run.id)
        return run
    if hatchet_run_id:
        run = await store.set_pipeline_hatchet_run(
            pipeline_id=run.id,
            hatchet_run_id=hatchet_run_id,
        )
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


async def execute_pipeline_stages(
    task_input: PipelineTaskInput,
    *,
    invoker: StageInvoker,
    wait_for_approval: Callable[[PipelineApprovalRequest], Awaitable[PipelineApprovalState]],
) -> dict[str, Any]:
    """Execute ordered cross-module pipeline stages using child tasks and HITL waits."""
    results: list[dict[str, Any]] = []
    pre_check_analysis_id: str | None = None
    case = task_input.case
    initial_fields = case.input_payload.get("extracted_data")
    extracted_data: dict[str, Any] = initial_fields if isinstance(initial_fields, dict) else {}
    artifacts = [artifact for artifact in case.artifacts if artifact.kind == "source_document"]

    def finish(status: str) -> dict[str, Any]:
        return {
            "case_id": case.case_id,
            "pipeline_run_id": task_input.pipeline_run_id,
            "status": status,
            "results": results,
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
        decision = await wait_for_approval(
            PipelineApprovalRequest(
                approval_id=approval_id,
                case_id=case.case_id,
                stage_name=stage.stage_name,
                initial_payload=initial_payload,
            )
        )
        results.append(
            {"stage": "four_eyes_gate", "approval_id": approval_id, "decision": decision.status}
        )
        return decision

    stages = task_input.stages
    if not stages and task_input.approval_id:
        decision = await wait_for_approval(
            PipelineApprovalRequest(approval_id=task_input.approval_id, case_id=case.case_id)
        )
        results.append(
            {
                "stage": "four_eyes_gate",
                "approval_id": task_input.approval_id,
                "decision": decision.status,
            }
        )
        return finish("completed" if decision.status == "approved" else decision.status)

    document_context: dict[str, IdpDocumentContext] = {}
    for position, stage in enumerate(stages):
        gate = None
        fraud_analysis_id = None
        stage_id = (
            f"{task_input.pipeline_run_id}:{position}" if task_input.pipeline_run_id else None
        )
        if isinstance(stage, FraudPreCheckStage):
            pre = await invoker.run_fraud_pre_check(
                FraudPreCheckInput(case=case, artifacts=artifacts, stage_id=stage_id)
            )
            pre_check_analysis_id = pre.analysis_id
            results.append({"stage": "fraud_pre_check", "output": pre.model_dump(mode="json")})
            if stage.short_circuit_on_critical and pre.short_circuit_recommended:
                return finish("short_circuited")
        elif isinstance(stage, IdpPipelineStage):
            idp_out = await invoker.run_idp(
                IdpStageInput(
                    case=case,
                    workflow_id=stage.workflow_id,
                    artifacts=artifacts,
                    stage_id=stage_id,
                )
            )
            extracted_data = dict(idp_out.extracted_data)
            document_context = idp_out.document_context
            results.append({"stage": "idp", "output": idp_out.model_dump(mode="json")})
            if idp_out.outcome == "failed":
                return finish("failed")
        elif isinstance(stage, FraudPostVerifyStage):
            post = await invoker.run_fraud_post_verify(
                FraudPostVerifyInput(
                    case=case,
                    artifacts=artifacts,
                    extracted_data=extracted_data,
                    document_context={
                        key: context
                        for key, context in document_context.items()
                        if key in extracted_data
                    },
                    pre_check_analysis_id=pre_check_analysis_id,
                    document_type=stage.document_type,
                    stage_id=stage_id,
                )
            )
            results.append({"stage": "fraud_post_verify", "output": post.model_dump(mode="json")})
            if post.requires_four_eyes:
                gate = FourEyesGateStage(stage_name="fraud_post_verify")
                fraud_analysis_id = post.analysis_id
        elif isinstance(stage, FourEyesGateStage):
            gate = stage

        if gate is not None:
            decision = await review(position, gate, fraud_analysis_id)
            if decision.status != "approved":
                return finish(decision.status)
            if decision.payload_snapshot is not None:
                case = case.model_copy(update={"input_payload": decision.payload_snapshot})
                reviewed_fields = decision.payload_snapshot.get("extracted_data")
                if isinstance(reviewed_fields, dict):
                    extracted_data = reviewed_fields

    return finish("completed")
