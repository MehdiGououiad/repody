"""Hatchet durable orchestrator worker for ``repody_core`` (``pool=core``)."""

from collections.abc import AsyncGenerator
from datetime import datetime, timedelta
from typing import Any

import structlog
from hatchet_sdk import (
    ConcurrencyStrategy,
    Context,
    DesiredWorkerLabel,
    DurableContext,
    EvictionPolicy,
    Hatchet,
    NonRetryableError,
    SleepCondition,
    UserEventCondition,
    WorkerLabel,
    or_,
)
from hatchet_sdk.runnables.workflow import BaseWorkflow, Standalone, Workflow
from hatchet_sdk.types.idempotency import TTLBasedIdempotencyConfig
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from repody_common.contracts import (
    FraudInspectFileInput,
    FraudInspectFileOutput,
    IdpExtractDocumentInput,
    IdpExtractDocumentOutput,
)
from repody_common.observability import setup_observability
from repody_core.app.pipelines import (
    acknowledge_dispatch,
    build_idp_stage_record,
    execute_pipeline_stages,
)
from repody_core.app.ports import PipelineDispatcher
from repody_core.domain.errors import ConflictError, CoreError, NotFoundError
from repody_core.domain.hashing import canonical_sha256
from repody_core.infra import db
from repody_core.infra.queue import (
    APPROVAL_DECIDED_EVENT,
    PIPELINE_WORKFLOW,
    HatchetEventPublisher,
    HatchetStageInvoker,
    hatchet,
)
from repody_core.infra.repository import SqlCoreStore
from repody_core.infra.storage import get_case_storage
from repody_core.schemas.cases import PipelineStatus
from repody_core.schemas.pipelines import (
    ExtractionCreditStart,
    FinalizeIdpStageInput,
    FinalizeIdpStageOutput,
    PipelineApprovalRequest,
    PipelineApprovalState,
    PipelineStageRecord,
    PipelineStatusReceipt,
    PipelineStatusUpdate,
    PipelineTaskInput,
)
from repody_core.settings import get_settings

log = structlog.get_logger(__name__)

_DB_HELPER_TIMEOUT = timedelta(seconds=30)


class PipelineDeadlineExceededError(RuntimeError):
    """The run passed its single deadline (``execution_timeout`` alone restarts on reassignment)."""


def _is_permanent_error(exc: Exception) -> bool:
    """Return True for deterministic domain/validation errors that must not be retried by Hatchet."""
    if isinstance(
        exc,
        (
            NotFoundError,
            ConflictError,
            ValidationError,
            ValueError,
            PipelineDeadlineExceededError,
        ),
    ):
        return True
    return isinstance(exc, CoreError) and 400 <= exc.status_code < 500


class DeadlineInvoker:
    """Refuses to start an agent stage once the run's deadline has passed."""

    def __init__(
        self, invoker: HatchetStageInvoker, ctx: DurableContext, deadline: datetime
    ) -> None:
        self._invoker = invoker
        self._ctx = ctx
        self._deadline = deadline

    async def _check(self) -> None:
        if await self._ctx.aio_now() >= self._deadline:
            raise PipelineDeadlineExceededError("The pipeline passed its deadline.")

    async def extract_documents(
        self, documents: list[IdpExtractDocumentInput], *, stage_id: str | None
    ) -> list[IdpExtractDocumentOutput]:
        await self._check()
        return await self._invoker.extract_documents(documents, stage_id=stage_id)

    async def inspect_files(
        self, files: list[FraudInspectFileInput], *, stage_id: str | None
    ) -> list[FraudInspectFileOutput]:
        await self._check()
        return await self._invoker.inspect_files(files, stage_id=stage_id)


async def lifespan() -> AsyncGenerator[None]:
    yield
    await db.get_engine().dispose()


async def recover_dispatches(_input: None, _ctx: Any) -> None:
    """Every minute: start the pipelines whose dispatch failed, and push the Checker decisions
    whose event failed (the waiting pipeline wakes only on that event or its deadline)."""
    async with db.system_session() as session:
        pending = await SqlCoreStore(session).pending_pipeline_dispatches(20)
        decisions = await SqlCoreStore(session).pending_decision_events(50)
    dispatcher = HatchetEventPublisher()
    for event in decisions:
        try:
            await dispatcher.publish_approval_decision(event)
            async with db.system_session() as session:
                await SqlCoreStore(session).mark_decision_event_pushed(
                    event.approval_id, event.decided_at
                )
        except Exception:  # retried on the next upkeep run
            log.warning(
                "approval_event_still_pending", approval_id=event.approval_id, exc_info=True
            )
    for pipeline_id, payload in pending:
        await _redispatch(dispatcher, pipeline_id, payload)


# A run Hatchet keeps refusing fails after this many minutes of the recovery cron.
MAX_DISPATCH_ATTEMPTS = 10


async def _redispatch(
    dispatcher: PipelineDispatcher, pipeline_id: str, payload: dict[str, Any]
) -> None:
    """Start one queued run; a run that can't be started fails instead of blocking the others."""
    try:
        item = PipelineTaskInput.model_validate(payload)
    except ValidationError as exc:
        # The error text repeats the payload's values: log only where it failed.
        fields = sorted({".".join(map(str, e["loc"])) for e in exc.errors()})
        log.error("pipeline_dispatch_input_invalid", pipeline_id=pipeline_id, fields=fields)  # noqa: TRY400
        async with db.system_session() as session:
            await SqlCoreStore(session).record_dispatch_failure(pipeline_id, max_attempts=1)
        return
    try:
        run_id = await dispatcher.dispatch_pipeline(item)
    except Exception as exc:  # retried by the recovery cron up to MAX_DISPATCH_ATTEMPTS
        async with db.system_session() as session:
            attempts = await SqlCoreStore(session).record_dispatch_failure(
                pipeline_id, max_attempts=MAX_DISPATCH_ATTEMPTS
            )
        log.warning(
            "pipeline_dispatch_still_pending",
            pipeline_id=pipeline_id,
            attempts=attempts,
            exc_info=exc,
        )
        return
    if run_id:
        async with db.system_session() as session:
            await acknowledge_dispatch(SqlCoreStore(session), dispatcher, pipeline_id, run_id)


async def read_pipeline_approval(
    input: PipelineApprovalRequest, _ctx: Any
) -> PipelineApprovalState:
    async with db.system_session() as session:
        store = SqlCoreStore(session)
        approval = await store.get_approval(input.approval_id)
        if approval is None and input.initial_payload is not None and input.stage_name:
            case = await store.get_case(input.case_id, account=None)
            if case is None:
                return PipelineApprovalState(status="invalid")
            try:
                approval = await store.create_approval(
                    approval_id=input.approval_id,
                    case_id=case.id,
                    stage_name=input.stage_name,
                    payload_snapshot=input.initial_payload,
                    payload_sha256=canonical_sha256(input.initial_payload),
                    actor_sub="system:pipeline",
                    account_id=case.account_id,
                )
            except IntegrityError:
                await session.rollback()
                approval = await store.get_approval(input.approval_id)
        if (
            approval is None
            or approval.case_id != input.case_id
            or (input.stage_name is not None and approval.stage_name != input.stage_name)
        ):
            return PipelineApprovalState(status="invalid")
        if approval.status == "approved":
            if (
                not approval.maker_sub
                or not approval.checker_sub
                or approval.maker_sub == approval.checker_sub
                or canonical_sha256(approval.payload_snapshot) != approval.payload_sha256
            ):
                return PipelineApprovalState(status="invalid")
            return PipelineApprovalState(
                status="approved",
                payload_snapshot=approval.payload_snapshot,
                checker_decided_at=approval.checker_decided_at,
            )
        return PipelineApprovalState(
            status=approval.status, checker_decided_at=approval.checker_decided_at
        )


async def record_pipeline_status(input: PipelineStatusUpdate, _ctx: Any) -> PipelineStatusReceipt:
    async with db.system_session() as session:
        try:
            await SqlCoreStore(session).set_pipeline_status(
                input.pipeline_id,
                input.status,
                hatchet_run_id=input.hatchet_run_id,
                error=input.error,
                latest_approval_id=input.latest_approval_id,
            )
        except ConflictError as exc:
            log.info(
                "pipeline_status_conflict",
                pipeline_id=input.pipeline_id,
                attempted=input.status,
                detail=exc.detail,
            )
            return PipelineStatusReceipt(accepted=False)
        except NotFoundError as exc:
            raise NonRetryableError(str(exc)) from exc
        return PipelineStatusReceipt()


async def begin_extraction_credit(input: ExtractionCreditStart, _ctx: Any) -> PipelineStatusReceipt:
    async with db.system_session() as session:
        try:
            accepted = await SqlCoreStore(session).begin_credit_stage(
                input.pipeline_id, input.stage_index
            )
        except Exception as exc:
            if _is_permanent_error(exc):
                raise NonRetryableError(str(exc)) from exc
            raise
        return PipelineStatusReceipt(accepted=accepted)


async def record_pipeline_stage_result(input: PipelineStageRecord, _ctx: Any) -> None:
    async with db.system_session() as session:
        try:
            await SqlCoreStore(session).record_stage_result(input)
        except Exception as exc:
            if _is_permanent_error(exc):
                raise NonRetryableError(str(exc)) from exc
            raise


async def finalize_idp_stage_task(
    input: FinalizeIdpStageInput, _ctx: Any
) -> FinalizeIdpStageOutput:
    """Non-durable child task performing S3 report reads, rules evaluation, and stage persistence."""
    try:
        record, summary = await build_idp_stage_record(input, storage=get_case_storage())
        if input.pipeline_id:
            async with db.system_session() as session:
                await SqlCoreStore(session).record_stage_result(record)
    except Exception as exc:
        if _is_permanent_error(exc):
            raise NonRetryableError(str(exc)) from exc
        raise
    return summary


async def wait_for_pipeline_approval(
    request: PipelineApprovalRequest,
    ctx: DurableContext,
    read_approval: Standalone[PipelineApprovalRequest, PipelineApprovalState],
    approval_sla: timedelta,
    *,
    initial_state: PipelineApprovalState | None = None,
    initial_read_at: datetime | None = None,
) -> PipelineApprovalState:
    """Wait durably for the Checker's decision, until the approval deadline.

    One durable wait per decision (https://docs.hatchet.run/v1/durable-event-waits.md): the
    decision's event wakes it, the deadline ends it. Every decision's event is pushed: the request
    pushes it and the upkeep cron retries a failed push. A re-read carries only the approval's id.
    """
    deadline = await ctx.aio_now() + approval_sla
    lookup = request.model_copy(update={"initial_payload": None})
    attempt = 0
    while True:
        if attempt == 0 and initial_state is not None:
            state = initial_state
            read_at = initial_read_at or await ctx.aio_now()
        else:
            read_at = await ctx.aio_now()
            state = await read_approval.aio_run(
                lookup, child_key=f"approval:{request.approval_id}:{attempt}"
            )
        if state.status == "invalid":
            return state
        if state.status in ("approved", "rejected"):
            if state.checker_decided_at is None or state.checker_decided_at > deadline:
                return PipelineApprovalState(status="timed_out")
            return state
        remaining = deadline - await ctx.aio_now()
        if remaining < timedelta(seconds=1):
            return PipelineApprovalState(status="timed_out")
        await ctx.aio_wait_for(
            or_(
                SleepCondition(remaining),
                UserEventCondition(
                    event_key=APPROVAL_DECIDED_EVENT,
                    scope=request.approval_id,
                    # Small skew buffer prevents missed wakes if API and worker clocks drift slightly.
                    consider_events_since=read_at - timedelta(seconds=30),
                ),
            ),
            signal_key=f"four-eyes:{request.approval_id}:{attempt}",
        )
        attempt += 1


def build_pipeline_workflows(
    client: Hatchet,
) -> tuple[
    Workflow[PipelineTaskInput],
    Standalone[PipelineApprovalRequest, PipelineApprovalState],
    Standalone[PipelineStatusUpdate, PipelineStatusReceipt],
    Standalone[PipelineStageRecord, None],
    Standalone[ExtractionCreditStart, PipelineStatusReceipt],
    Standalone[FinalizeIdpStageInput, FinalizeIdpStageOutput],
    Workflow[None],
]:
    """Build Core's Hatchet durable pipeline workflow, failure hook, and non-durable helper tasks."""
    settings = get_settings()
    invoker = HatchetStageInvoker(client)
    core_pool = [DesiredWorkerLabel(key="pool", value="core", required=True)]
    upkeep = client.workflow(
        name="core.pipeline_dispatch_recovery",
        on_crons=["* * * * *"],
        concurrency=ConcurrencyStrategy(
            expression="'core-pipeline-dispatch'",
            max_runs=1,
            strategy="CANCEL_NEWEST",
        ),
    )

    upkeep.task(execution_timeout=timedelta(seconds=50), desired_worker_labels=core_pool)(
        recover_dispatches
    )
    read_approval = client.task(
        name="core.pipeline_approval",
        input_validator=PipelineApprovalRequest,
        execution_timeout=_DB_HELPER_TIMEOUT,
        desired_worker_labels=core_pool,
        retries=2,
    )(read_pipeline_approval)
    record_status = client.task(
        name="core.pipeline_status",
        input_validator=PipelineStatusUpdate,
        execution_timeout=_DB_HELPER_TIMEOUT,
        desired_worker_labels=core_pool,
        retries=2,
    )(record_pipeline_status)
    record_stage = client.task(
        name="core.pipeline_stage_result",
        input_validator=PipelineStageRecord,
        execution_timeout=_DB_HELPER_TIMEOUT,
        desired_worker_labels=core_pool,
        retries=2,
    )(record_pipeline_stage_result)

    begin_credit_stage = client.task(
        name="core.begin_extraction_credit",
        input_validator=ExtractionCreditStart,
        execution_timeout=_DB_HELPER_TIMEOUT,
        desired_worker_labels=core_pool,
        retries=2,
    )(begin_extraction_credit)

    finalize_idp = client.task(
        name="core.finalize_idp_stage",
        input_validator=FinalizeIdpStageInput,
        execution_timeout=timedelta(seconds=60),
        desired_worker_labels=core_pool,
        retries=2,
    )(finalize_idp_stage_task)

    pipeline = client.workflow(
        name=PIPELINE_WORKFLOW,
        input_validator=PipelineTaskInput,
        concurrency=ConcurrencyStrategy(
            expression=(
                "has(input.case.account_id) && input.case.account_id != null "
                "? input.case.account_id : '__default__'"
            ),
            max_runs=settings.max_concurrent_pipelines_per_account,
            strategy="GROUP_ROUND_ROBIN",
        ),
        idempotency=TTLBasedIdempotencyConfig(
            key_expression="has(input.pipeline_run_id) && input.pipeline_run_id != null "
            "? input.pipeline_run_id : input.case.case_id",
            ttl=timedelta(days=7),
        ),
    )

    approval_sla = timedelta(hours=settings.approval_sla_hours)
    run_budget = approval_sla + timedelta(hours=1)

    @pipeline.durable_task(
        name="execute",
        execution_timeout=run_budget,
        # Evicted after 15 minutes of waiting (e.g. a Checker for days), so a waiting run frees
        # its durable slot without racing normal Modal GPU cold starts; disable capacity eviction
        # so active GPU/fraud tasks are never killed mid-flight (https://docs.hatchet.run/v1/task-eviction).
        eviction_policy=EvictionPolicy(ttl=timedelta(minutes=15), allow_capacity_eviction=False),
        schedule_timeout=timedelta(hours=1),
        desired_worker_labels=core_pool,
    )
    async def execute_pipeline(input: PipelineTaskInput, ctx: DurableContext) -> dict[str, Any]:
        status_step = 0
        # One deadline for the whole run, recorded in the durable log: execution_timeout restarts
        # when Hatchet reassigns the task, and each gate would otherwise get a full SLA.
        deadline = await ctx.aio_now() + run_budget

        async def set_status(
            status: PipelineStatus,
            *,
            error: str | None = None,
            latest_approval_id: str | None = None,
        ) -> bool:
            nonlocal status_step
            if not input.pipeline_run_id:
                return True
            status_step += 1
            receipt = await record_status.aio_run(
                PipelineStatusUpdate(
                    pipeline_id=input.pipeline_run_id,
                    status=status,
                    hatchet_run_id=ctx.workflow_run_id,
                    error=error,
                    latest_approval_id=latest_approval_id,
                ),
                child_key=f"status:{input.pipeline_run_id}:{status_step}",
            )
            return receipt.accepted

        async def on_stage_result(record: PipelineStageRecord) -> None:
            if input.pipeline_run_id:
                await record_stage.aio_run(
                    record,
                    child_key=f"stage_result:{input.pipeline_run_id}:{record.stage_index}",
                )

        async def begin_extraction(stage_index: int) -> bool:
            if not input.pipeline_run_id:
                return False
            receipt = await begin_credit_stage.aio_run(
                ExtractionCreditStart(pipeline_id=input.pipeline_run_id, stage_index=stage_index),
                child_key=f"credit:{input.pipeline_run_id}:{stage_index}",
            )
            return receipt.accepted

        async def finalize_idp_stage(payload: FinalizeIdpStageInput) -> FinalizeIdpStageOutput:
            return await finalize_idp.aio_run(
                payload,
                child_key=(
                    f"finalize_idp:{payload.pipeline_id or input.case.case_id}:{payload.stage_index}"
                ),
            )

        async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
            # Create or load the ApprovalTask first, then link latest_approval_id on PipelineRun.
            initial_read_at = await ctx.aio_now()
            initial_state = await read_approval.aio_run(
                request, child_key=f"approval:{request.approval_id}:init"
            )
            if initial_state.status == "invalid":
                return initial_state
            if not await set_status("waiting_approval", latest_approval_id=request.approval_id):
                return PipelineApprovalState(status="invalid")
            remaining = deadline - await ctx.aio_now()
            state = await wait_for_pipeline_approval(
                request,
                ctx,
                read_approval,
                min(approval_sla, remaining),
                initial_state=initial_state,
                initial_read_at=initial_read_at,
            )
            if state.status == "approved" and not await set_status("running"):
                return PipelineApprovalState(status="invalid")
            return state

        if not await set_status("running"):
            return {
                "case_id": input.case.case_id,
                "pipeline_run_id": input.pipeline_run_id,
                "status": "already_terminal",
            }
        try:
            result = await execute_pipeline_stages(
                input,
                invoker=DeadlineInvoker(invoker, ctx, deadline),
                wait_for_approval=wait_for_approval,
                on_stage_result=on_stage_result,
                begin_extraction=begin_extraction,
                finalize_idp_stage=finalize_idp_stage,
            )
        except Exception as exc:
            await set_status("failed", error=str(exc) or "Pipeline stage failed.")
            if _is_permanent_error(exc):
                raise NonRetryableError(str(exc)) from exc
            raise
        if result["status"] == "cancelled":
            return result
        status: PipelineStatus
        error_msg: str | None = None
        if result["status"] == "completed":
            status = "done"
        elif result["status"] == "rejected":
            status = "rejected"
        else:
            status = "failed"
            error_msg = f"Pipeline ended with status: {result['status']}."
        await set_status(status, error=error_msg)
        return result

    @pipeline.on_failure_task(
        retries=2,
        execution_timeout=_DB_HELPER_TIMEOUT,
    )
    async def on_pipeline_failure(input: PipelineTaskInput, _ctx: Context) -> None:
        if not input.pipeline_run_id:
            return
        async with db.system_session() as session:
            try:
                await SqlCoreStore(session).set_pipeline_status(
                    input.pipeline_run_id,
                    "failed",
                    hatchet_run_id=_ctx.workflow_run_id,
                    error="Pipeline execution terminated unexpectedly.",
                )
            except ConflictError:
                log.info(
                    "pipeline_failure_hook_already_terminal",
                    pipeline_id=input.pipeline_run_id,
                )

    return (
        pipeline,
        read_approval,
        record_status,
        record_stage,
        begin_credit_stage,
        finalize_idp,
        upkeep,
    )


async def prune_access_requests(_input: None, _ctx: Any) -> None:
    async with db.system_session() as session:
        await SqlCoreStore(session).prune_access_requests(
            retention_days=get_settings().access_request_retention_days
        )


async def anchor_audit_checkpoints(_input: None, _ctx: Any) -> None:
    """Daily cron anchoring per-account audit chain tips into ``audit_checkpoints`` and logs."""
    async with db.system_session() as session:
        anchored = await SqlCoreStore(session).anchor_audit_checkpoints()
    for item in anchored:
        log.info("audit.checkpoint.anchored", **item)


def main() -> None:
    """Start the ``pool=core`` Hatchet worker."""
    settings = get_settings()
    setup_observability(
        settings.deployment_environment,
        log_json=settings.log_json,
        debug=settings.debug,
        quiet_health_paths=(),
    )
    client = hatchet()
    core_pool = [DesiredWorkerLabel(key="pool", value="core", required=True)]
    workflows: list[BaseWorkflow[Any]] = list(build_pipeline_workflows(client))
    workflows.append(
        client.task(
            name="core.prune_access_requests",
            on_crons=["13 3 * * *"],
            execution_timeout=timedelta(minutes=2),
            concurrency=ConcurrencyStrategy(
                expression="'core-prune-access-requests'",
                max_runs=1,
                strategy="CANCEL_NEWEST",
            ),
            desired_worker_labels=core_pool,
        )(prune_access_requests)
    )
    workflows.append(
        client.task(
            name="core.anchor_audit_checkpoints",
            on_crons=["17 2 * * *"],
            execution_timeout=timedelta(minutes=2),
            concurrency=ConcurrencyStrategy(
                expression="'core-anchor-audit-checkpoints'",
                max_runs=1,
                strategy="CANCEL_NEWEST",
            ),
            desired_worker_labels=core_pool,
        )(anchor_audit_checkpoints)
    )
    worker = client.worker(
        "repody-core-worker",
        slots=settings.worker_concurrency,
        durable_slots=settings.worker_concurrency,
        labels=[WorkerLabel(key="pool", value="core")],
        workflows=workflows,
        lifespan=lifespan,
    )
    worker.start()


if __name__ == "__main__":
    main()
