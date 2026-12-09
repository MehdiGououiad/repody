"""Hatchet durable orchestrator worker for ``repody_core`` (``pool=core``)."""

from collections.abc import AsyncGenerator, Generator
from contextlib import contextmanager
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
    Standalone,
    TTLBasedIdempotencyConfig,
    UserEventCondition,
    WorkerLabel,
    Workflow,
    or_,
)
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from repody_common.contracts import (
    PIPELINE_WORKFLOW,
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
from repody_core.app.ports import PipelineDispatcher, StageInvoker
from repody_core.domain.errors import ConflictError, CoreError, NotFoundError
from repody_core.domain.hashing import canonical_sha256
from repody_core.infra import db
from repody_core.infra.queue import (
    APPROVAL_DECIDED_EVENT,
    HatchetEventPublisher,
    HatchetStageInvoker,
    hatchet,
    task_errors,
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
_CORE_POOL = [DesiredWorkerLabel(key="pool", value="core", required=True)]


class PipelineDeadlineExceededError(RuntimeError):
    """The run passed its single deadline (``execution_timeout`` alone restarts on reassignment)."""


def _is_permanent_error(exc: Exception) -> bool:
    """A deterministic failure (bad input, 4xx domain error, passed deadline): retrying can't help."""
    return isinstance(exc, ValueError) or _is_expected_failure(exc)  # pydantic's ValueError too


def _is_expected_failure(exc: Exception) -> bool:
    """A failure the client caused or the rules foresee: not a fault to report to Bugsink."""
    if isinstance(exc, PipelineDeadlineExceededError):
        return True
    return isinstance(exc, CoreError) and 400 <= exc.status_code < 500


def client_error(exc: BaseException) -> str:
    """The failure as the client sees it: one line, never a child task's traceback (kept in logs)."""
    child_errors = task_errors(exc)
    text = child_errors[0].exc if child_errors else str(exc)
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return first_line[:500] or "Pipeline stage failed."


@contextmanager
def _fail_fast_on_permanent_errors() -> Generator[None]:
    """Hatchet retries the task unless the error is permanent (``NonRetryableError``)."""
    try:
        yield
    except Exception as exc:
        if _is_permanent_error(exc):
            raise NonRetryableError(str(exc)) from exc
        raise


class DeadlineInvoker:
    """Refuses to start an agent stage once the run's deadline has passed."""

    def __init__(self, invoker: StageInvoker, ctx: DurableContext, deadline: datetime) -> None:
        self._invoker = invoker
        self._ctx = ctx
        self._deadline = deadline

    async def _check(self) -> None:
        if await self._ctx.aio_now() >= self._deadline:
            raise PipelineDeadlineExceededError("The pipeline passed its deadline.")

    async def extract_documents(
        self, documents: list[IdpExtractDocumentInput], *, stage_id: str
    ) -> list[IdpExtractDocumentOutput]:
        await self._check()
        return await self._invoker.extract_documents(documents, stage_id=stage_id)

    async def inspect_files(
        self, files: list[FraudInspectFileInput], *, stage_id: str
    ) -> list[FraudInspectFileOutput]:
        await self._check()
        return await self._invoker.inspect_files(files, stage_id=stage_id)


async def lifespan() -> AsyncGenerator[None]:
    try:
        yield
    finally:
        await db.get_engine().dispose()


async def recover_dispatches(_input: None, _ctx: Context) -> None:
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
    input: PipelineApprovalRequest, _ctx: Context
) -> PipelineApprovalState:
    async with db.account_session(input.account_id) as session:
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


async def record_pipeline_status(
    input: PipelineStatusUpdate, _ctx: Context
) -> PipelineStatusReceipt:
    async with db.account_session(input.account_id) as session:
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


async def begin_extraction_credit(
    input: ExtractionCreditStart, _ctx: Context
) -> PipelineStatusReceipt:
    with _fail_fast_on_permanent_errors():
        async with db.account_session(input.account_id) as session:
            accepted = await SqlCoreStore(session).begin_credit_stage(
                input.pipeline_id, input.stage_index
            )
    return PipelineStatusReceipt(accepted=accepted)


async def record_pipeline_stage_result(input: PipelineStageRecord, _ctx: Context) -> None:
    with _fail_fast_on_permanent_errors():
        async with db.account_session(input.account_id) as session:
            await SqlCoreStore(session).record_stage_result(input)


async def finalize_idp_stage_task(
    input: FinalizeIdpStageInput, _ctx: Context
) -> FinalizeIdpStageOutput:
    """Read the IDP reports, apply the rules, and record the stage (a child of the pipeline)."""
    with _fail_fast_on_permanent_errors():
        record, summary = await build_idp_stage_record(input, storage=get_case_storage())
        async with db.account_session(record.account_id) as session:
            await SqlCoreStore(session).record_stage_result(record)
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


async def prune_access_requests(_input: None, _ctx: Context) -> None:
    async with db.system_session() as session:
        await SqlCoreStore(session).prune_access_requests(
            retention_days=get_settings().access_request_retention_days
        )


async def anchor_audit_checkpoints(_input: None, _ctx: Context) -> None:
    """Daily cron anchoring per-account audit chain tips into ``audit_checkpoints`` and logs."""
    async with db.system_session() as session:
        anchored = await SqlCoreStore(session).anchor_audit_checkpoints()
    for item in anchored:
        log.info("audit.checkpoint.anchored", **item)


def _single_run(name: str) -> ConcurrencyStrategy:
    """A cron job runs once at a time: a run that starts while one is in progress is dropped."""
    return ConcurrencyStrategy(expression=f"'{name}'", max_runs=1, strategy="CANCEL_NEWEST")


def build_workflows(client: Hatchet) -> list[Workflow[Any] | Standalone[Any, Any]]:
    """Core's workflows: the durable pipeline, its child tasks, and the cron jobs."""
    settings = get_settings()
    invoker = HatchetStageInvoker(client)

    upkeep = client.task(
        name="core.pipeline_dispatch_recovery",
        on_crons=["* * * * *"],
        execution_timeout=timedelta(seconds=50),
        concurrency=_single_run("core-pipeline-dispatch"),
        desired_worker_labels=_CORE_POOL,
    )(recover_dispatches)
    prune = client.task(
        name="core.prune_access_requests",
        on_crons=["13 3 * * *"],
        execution_timeout=timedelta(minutes=2),
        concurrency=_single_run("core-prune-access-requests"),
        desired_worker_labels=_CORE_POOL,
    )(prune_access_requests)
    anchor = client.task(
        name="core.anchor_audit_checkpoints",
        on_crons=["17 2 * * *"],
        execution_timeout=timedelta(minutes=2),
        concurrency=_single_run("core-anchor-audit-checkpoints"),
        desired_worker_labels=_CORE_POOL,
    )(anchor_audit_checkpoints)
    read_approval = client.task(
        name="core.pipeline_approval",
        input_validator=PipelineApprovalRequest,
        execution_timeout=_DB_HELPER_TIMEOUT,
        desired_worker_labels=_CORE_POOL,
        retries=2,
    )(read_pipeline_approval)
    record_status = client.task(
        name="core.pipeline_status",
        input_validator=PipelineStatusUpdate,
        execution_timeout=_DB_HELPER_TIMEOUT,
        desired_worker_labels=_CORE_POOL,
        retries=2,
    )(record_pipeline_status)
    record_stage = client.task(
        name="core.pipeline_stage_result",
        input_validator=PipelineStageRecord,
        execution_timeout=_DB_HELPER_TIMEOUT,
        desired_worker_labels=_CORE_POOL,
        retries=2,
    )(record_pipeline_stage_result)
    begin_credit_stage = client.task(
        name="core.begin_extraction_credit",
        input_validator=ExtractionCreditStart,
        execution_timeout=_DB_HELPER_TIMEOUT,
        desired_worker_labels=_CORE_POOL,
        retries=2,
    )(begin_extraction_credit)
    finalize_idp = client.task(
        name="core.finalize_idp_stage",
        input_validator=FinalizeIdpStageInput,
        execution_timeout=timedelta(seconds=60),
        desired_worker_labels=_CORE_POOL,
        retries=2,
    )(finalize_idp_stage_task)

    # No per-account concurrency on the pipeline itself: a run waiting on a review still holds a
    # workflow concurrency slot, evicted or not (seen on staging: 4 runs waiting on a Checker held
    # every slot of their account, and its new pipelines stayed queued). Fairness between accounts
    # sits on the work: the IDP and Fraud tasks each have a per-account round-robin limit.
    pipeline = client.workflow(
        name=PIPELINE_WORKFLOW,
        input_validator=PipelineTaskInput,
        idempotency=TTLBasedIdempotencyConfig(
            key_expression="input.pipeline_run_id",
            ttl=timedelta(days=7),
        ),
    )

    approval_sla = timedelta(hours=settings.approval_sla_hours)
    run_budget = approval_sla + timedelta(hours=1)

    @pipeline.durable_task(
        name="execute",
        execution_timeout=run_budget,
        # A run waiting 15 minutes (on a Checker, often for days) gives up its durable slot, and a
        # waiting run gives it up at once when the worker needs it for a new run, so one account's
        # queued work cannot hold every slot. Eviction only parks the waiting parent: its child
        # tasks keep running, and it replays from its durable log when woken
        # (https://docs.hatchet.run/v1/task-eviction).
        eviction_policy=EvictionPolicy(ttl=timedelta(minutes=15), allow_capacity_eviction=True),
        schedule_timeout=timedelta(hours=1),
        desired_worker_labels=_CORE_POOL,
    )
    async def execute_pipeline(input: PipelineTaskInput, ctx: DurableContext) -> dict[str, Any]:
        status_step = 0
        # One deadline for the whole run, recorded in the durable log: execution_timeout restarts
        # when Hatchet reassigns the task, and each gate would otherwise get a full SLA.
        deadline = await ctx.aio_now() + run_budget

        pipeline_id = input.pipeline_run_id
        account_id = input.case.account_id

        async def set_status(
            status: PipelineStatus,
            *,
            error: str | None = None,
            latest_approval_id: str | None = None,
        ) -> bool:
            nonlocal status_step
            status_step += 1
            receipt = await record_status.aio_run(
                PipelineStatusUpdate(
                    pipeline_id=pipeline_id,
                    account_id=account_id,
                    status=status,
                    hatchet_run_id=ctx.workflow_run_id,
                    error=error,
                    latest_approval_id=latest_approval_id,
                ),
                child_key=f"status:{pipeline_id}:{status_step}",
            )
            return receipt.accepted

        async def save_stage(record: PipelineStageRecord) -> None:
            await record_stage.aio_run(
                record, child_key=f"stage_result:{pipeline_id}:{record.stage_index}"
            )

        async def begin_extraction(stage_index: int) -> bool:
            receipt = await begin_credit_stage.aio_run(
                ExtractionCreditStart(
                    pipeline_id=pipeline_id, account_id=account_id, stage_index=stage_index
                ),
                child_key=f"credit:{pipeline_id}:{stage_index}",
            )
            return receipt.accepted

        async def finalize_idp_stage(payload: FinalizeIdpStageInput) -> FinalizeIdpStageOutput:
            return await finalize_idp.aio_run(
                payload, child_key=f"finalize_idp:{pipeline_id}:{payload.stage_index}"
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
                "pipeline_run_id": pipeline_id,
                "status": "already_terminal",
            }
        try:
            result = await execute_pipeline_stages(
                input,
                invoker=DeadlineInvoker(invoker, ctx, deadline),
                wait_for_approval=wait_for_approval,
                record_stage=save_stage,
                begin_extraction=begin_extraction,
                finalize_idp_stage=finalize_idp_stage,
            )
        except Exception as exc:
            # Errors reach Bugsink only at error level. An expected outcome (refused documents, a
            # 4xx domain error, a passed deadline) stays a warning. Hatchet reports a retryable
            # failure itself after its last retry, but logs a non-retryable one at info only, so
            # an unexpected permanent failure is reported here.
            permanent = _is_permanent_error(exc)
            report = log.error if permanent and not _is_expected_failure(exc) else log.warning
            report("pipeline_failed", pipeline_id=pipeline_id, exc_info=exc)
            await set_status("failed", error=client_error(exc))
            if permanent:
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

    @pipeline.on_failure_task(retries=2, execution_timeout=_DB_HELPER_TIMEOUT)
    async def on_pipeline_failure(input: PipelineTaskInput, ctx: Context) -> None:
        async with db.account_session(input.case.account_id) as session:
            try:
                await SqlCoreStore(session).set_pipeline_status(
                    input.pipeline_run_id,
                    "failed",
                    hatchet_run_id=ctx.workflow_run_id,
                    error="Pipeline execution terminated unexpectedly.",
                )
            except ConflictError:
                log.info(
                    "pipeline_failure_hook_already_terminal",
                    pipeline_id=input.pipeline_run_id,
                )

    return [
        pipeline,
        read_approval,
        record_status,
        record_stage,
        begin_credit_stage,
        finalize_idp,
        upkeep,
        prune,
        anchor,
    ]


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
    worker = client.worker(
        "repody-core-worker",
        slots=settings.worker_concurrency,
        durable_slots=settings.worker_concurrency,
        labels=[WorkerLabel(key="pool", value="core")],
        workflows=[*build_workflows(client)],
        lifespan=lifespan,
    )
    worker.start()


if __name__ == "__main__":
    main()
