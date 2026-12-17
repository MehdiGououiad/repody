"""Hatchet durable orchestrator worker for ``repody_core`` (``pool=core``)."""

import asyncio
from collections.abc import AsyncGenerator, Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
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

from repody_common.cancellation import cancel_started_runs
from repody_common.contracts import (
    IDP_REPORT_WRITE_ERROR,
    PIPELINE_WORKFLOW,
    FourEyesApprovalEvent,
    FraudInspectFileInput,
    FraudInspectFileOutput,
    IdpExtractDocumentInput,
    IdpExtractDocumentOutput,
)
from repody_common.observability import bind_log_context, setup_observability
from repody_common.storage import StorageUnavailableError
from repody_core.app.approvals import resolve_pipeline_approval
from repody_core.app.fraud_stage import restore_fraud_evidence
from repody_core.app.pipelines import (
    acknowledge_dispatch,
    build_idp_stage_record,
    build_split_record,
    certain_invoice_starts,
    check_task_payload,
    execute_pipeline_stages,
    get_pipeline,
)
from repody_core.app.ports import EventPublisher, PipelineDispatcher, StageInvoker
from repody_core.app.workflow_runs import split_invoices
from repody_core.domain.errors import (
    ConflictError,
    CoreError,
    DocumentsRefusedError,
    NotFoundError,
)
from repody_core.infra import db
from repody_core.infra.entitlements import EnvEntitlementProvider
from repody_core.infra.models import DeletedCase
from repody_core.infra.queue import (
    APPROVAL_DECIDED_EVENT,
    HatchetEventPublisher,
    HatchetStageInvoker,
    hatchet,
    refusal_reason,
    task_errors,
)
from repody_core.infra.repos.pipelines import RunCheck
from repody_core.infra.repository import SqlCoreStore
from repody_core.infra.storage import get_case_storage
from repody_core.schemas.cases import PipelineStatus, RunErrorCode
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
    SplitCase,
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
    """Only known public errors can enter a client-visible run record."""
    errors = task_errors(exc)
    if any(error.exc_type == IDP_REPORT_WRITE_ERROR for error in errors):
        return "The extraction report could not be verified."
    if isinstance(exc, StorageUnavailableError) or any(
        error.exc_type == StorageUnavailableError.__name__ for error in errors
    ):
        return str(StorageUnavailableError())
    text = (
        str(exc)
        if isinstance(exc, (CoreError, PipelineDeadlineExceededError))
        else refusal_reason(exc)
    )
    if not text:
        return "Pipeline stage failed."
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return first_line[:500] or "Pipeline stage failed."


def failure_code(exc: BaseException) -> RunErrorCode:
    if isinstance(exc, PipelineDeadlineExceededError):
        return "timed_out"
    if isinstance(exc, StorageUnavailableError) or any(
        error.exc_type == StorageUnavailableError.__name__ for error in task_errors(exc)
    ):
        return "service_unavailable"
    refused = isinstance(exc, DocumentsRefusedError) or refusal_reason(exc) is not None
    return "document_refused" if refused else "failed"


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

    async def check_deadline(self) -> None:
        if await self._ctx.aio_now() >= self._deadline:
            raise PipelineDeadlineExceededError("The pipeline passed its deadline.")

    async def extract_documents(
        self, documents: list[IdpExtractDocumentInput], *, stage_id: str
    ) -> list[IdpExtractDocumentOutput]:
        await self.check_deadline()
        return await self._invoker.extract_documents(documents, stage_id=stage_id)

    async def inspect_files(
        self, files: list[FraudInspectFileInput], *, stage_id: str
    ) -> list[FraudInspectFileOutput]:
        await self.check_deadline()
        return await self._invoker.inspect_files(files, stage_id=stage_id)


async def lifespan() -> AsyncGenerator[None]:
    try:
        yield
    finally:
        await db.get_engine().dispose()


async def recover_dispatches(_input: None, _ctx: Context) -> None:
    """Run both queues independently, leaving time for cleanup before Hatchet's 50s limit."""
    if not get_settings().hatchet_enabled:
        return
    dispatcher = HatchetEventPublisher()
    try:
        async with asyncio.timeout(40), asyncio.TaskGroup() as group:
            group.create_task(_recover_decisions(dispatcher))
            await _recover_pipelines(dispatcher)
    except TimeoutError:
        log.warning("dispatch_recovery_budget_exhausted")


async def _recover_decisions(dispatcher: EventPublisher) -> None:
    async with db.system_session() as session:
        decisions = await SqlCoreStore(session).pending_decision_events(50)
    if decisions:
        log.info(
            "approval_recovery_batch",
            count=len(decisions),
            oldest_seconds=(datetime.now(UTC) - decisions[0].decided_at).total_seconds(),
        )
    for event in decisions:
        await _deliver_decision(dispatcher, event)


async def _deliver_decision(dispatcher: EventPublisher, event: FourEyesApprovalEvent) -> None:
    try:
        async with asyncio.timeout(5):
            await dispatcher.publish_approval_decision(event)
        async with db.system_session() as session:
            await SqlCoreStore(session).mark_decision_event_pushed(
                event.approval_id, event.decided_at
            )
    except Exception as exc:  # noqa: BLE001 - leave unconfirmed deliveries pending without logging payloads
        log.warning(
            "approval_event_still_pending", approval_id=event.approval_id, reason=type(exc).__name__
        )


async def _recover_pipelines(dispatcher: PipelineDispatcher) -> None:
    async with db.system_session() as session:
        pending = await SqlCoreStore(session).pending_pipeline_dispatches(20)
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
        async with asyncio.timeout(5):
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
    input: PipelineApprovalRequest, ctx: Context
) -> PipelineApprovalState:
    with (
        bind_log_context(
            pipeline_id=input.checkpoint_pipeline_id,
            case_id=input.case_id,
            account_id=input.account_id,
            approval_id=input.approval_id,
            workflow_run_id=getattr(ctx, "workflow_run_id", None),
        ),
        _fail_fast_on_permanent_errors(),
    ):
        async with db.account_session(input.account_id) as session:
            state = await resolve_pipeline_approval(SqlCoreStore(session), input)
        check_task_payload(state)
        return state


async def record_pipeline_status(
    input: PipelineStatusUpdate, ctx: Context
) -> PipelineStatusReceipt:
    with bind_log_context(
        pipeline_id=input.pipeline_id,
        account_id=input.account_id,
        workflow_run_id=getattr(ctx, "workflow_run_id", None),
    ):
        async with db.account_session(input.account_id) as session:
            try:
                await SqlCoreStore(session).set_pipeline_status(
                    input.pipeline_id,
                    input.status,
                    hatchet_run_id=input.hatchet_run_id,
                    error=input.error,
                    error_code=input.error_code,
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
    input: ExtractionCreditStart, ctx: Context
) -> PipelineStatusReceipt:
    with (
        bind_log_context(
            pipeline_id=input.pipeline_id,
            account_id=input.account_id,
            workflow_run_id=getattr(ctx, "workflow_run_id", None),
        ),
        _fail_fast_on_permanent_errors(),
    ):
        async with db.account_session(input.account_id) as session:
            accepted = await SqlCoreStore(session).begin_credit_stage(
                input.pipeline_id, input.stage_index
            )
    return PipelineStatusReceipt(accepted=accepted)


async def record_pipeline_stage_result(input: PipelineStageRecord, ctx: Context) -> None:
    with (
        bind_log_context(
            pipeline_id=input.pipeline_id,
            case_id=input.case_id,
            account_id=input.account_id,
            workflow_run_id=getattr(ctx, "workflow_run_id", None),
        ),
        _fail_fast_on_permanent_errors(),
    ):
        record = (
            await restore_fraud_evidence(input, get_case_storage()) if input.fraud_files else input
        )
        async with db.account_session(input.account_id) as session:
            await SqlCoreStore(session).record_stage_result(record)


async def finalize_idp_stage_task(
    input: FinalizeIdpStageInput, ctx: Context
) -> FinalizeIdpStageOutput:
    """Read the IDP reports, apply the rules, and record the stage (a child of the pipeline)."""
    with (
        bind_log_context(
            pipeline_id=input.pipeline_id,
            case_id=input.case_id,
            account_id=input.account_id,
            workflow_run_id=getattr(ctx, "workflow_run_id", None),
        ),
        _fail_fast_on_permanent_errors(),
    ):
        async with db.account_session(input.account_id) as session:
            store = SqlCoreStore(session)
            existing = await store.pipelines.get_idp_handoff(input)
            if existing is not None:
                return existing
            case = await store.get_case(input.case_id, account=input.account_id)
        if case is None:
            raise NotFoundError("Case not found.")
        # Release the read transaction before accessing storage. Two simultaneous
        # attempts may both compute, so return the winner under the pipeline lock.
        storage = get_case_storage()
        starts = await certain_invoice_starts(input, storage=storage)
        split: list[SplitCase] = []
        if starts:
            async with db.account_session(input.account_id) as session:
                store = SqlCoreStore(session)
                run = await get_pipeline(
                    store, pipeline_id=input.pipeline_id, account_id=input.account_id
                )
                split = await split_invoices(
                    store,
                    EnvEntitlementProvider(),
                    storage,
                    case=case,
                    run=run,
                    stage_index=input.stage_index,
                    starts=starts,
                )
        if starts and len(split) == len(starts):
            record, summary = build_split_record(input, split)
        else:
            record, summary = await build_idp_stage_record(
                input, storage=storage, received_at=case.created_at
            )
            # A person finishes what could not start, knowing what did.
            record.output.update(
                {"split_into": [part.model_dump() for part in split]} if split else {}
            )
        async with db.account_session(record.account_id) as session:
            return await SqlCoreStore(session).pipelines.record_idp_stage(record, summary)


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
                    expression="input.decision != 'returned_to_maker'",
                    # Small skew buffer on the first wait prevents missed wakes on minor clock drift.
                    consider_events_since=(
                        read_at - timedelta(seconds=30) if attempt == 0 else read_at
                    ),
                ),
            ),
            signal_key=f"four-eyes:{request.approval_id}:{attempt}",
        )
        attempt += 1


async def reconcile_runs(_input: None, _ctx: Context) -> None:
    """Repair missed terminal writes and redeliver cancellation outside the dispatch cron."""
    async with db.system_session() as session:
        checks = await SqlCoreStore(session).pipelines.claim_run_checks(limit=10)
    slots = asyncio.Semaphore(4)

    async def check_one(check: RunCheck) -> None:
        async with slots:
            try:
                async with asyncio.timeout(5):
                    await _reconcile_run(check)
            except (ConflictError, NotFoundError):
                # A concurrent terminal write or deletion won the row lock.
                log.info("pipeline_recovery_superseded", pipeline_id=check.pipeline_id)
            except Exception as exc:  # noqa: BLE001 - isolate each SDK/DB failure without logging payloads
                # Missing engine history and transport failures prove no business outcome.
                log.warning(
                    "pipeline_recovery_deferred",
                    pipeline_id=check.pipeline_id,
                    hatchet_run_id=check.run_id,
                    reason=type(exc).__name__,
                )

    async with asyncio.TaskGroup() as group:
        for check in checks:
            group.create_task(check_one(check))


async def _reconcile_run(check: RunCheck) -> None:
    runs = hatchet().runs
    try:
        async with asyncio.timeout(2):
            status = await runs.aio_get_status(check.run_id)
    except Exception:
        # Status reads use gRPC. The REST cancellation endpoint may still be healthy.
        if check.cancel:
            await runs.aio_cancel(check.run_id)
        raise
    if status not in ("FAILED", "CANCELLED", "COMPLETED"):
        if check.cancel:
            # Acknowledgement only means accepted. Keep the intent until a terminal read.
            await runs.aio_cancel(check.run_id)
        return

    if check.cancel:
        # The run is over, so it starts nothing more; what it started before can still be running.
        await cancel_started_runs(runs, check.run_id)
    async with db.account_session(check.account_id) as session:
        repo = SqlCoreStore(session).pipelines
        if check.cancel:
            await repo.confirm_cancellation(check.pipeline_id, check.run_id)
            return
        # The durable parent commits Core's result before it returns. Engine completion
        # alone cannot reconstruct a missing decision, stage receipt or debit.
        error = None
        if status == "FAILED":
            error = "Pipeline execution terminated unexpectedly."
        elif status == "COMPLETED":
            error = "Workflow ended without a recorded pipeline outcome."
        await repo.set_pipeline_status(
            check.pipeline_id,
            "cancelled" if status == "CANCELLED" else "failed",
            hatchet_run_id=check.run_id,
            error=error,
        )


# A task that was told to stop may still store a file it had already made.
_FILES_SETTLE = timedelta(minutes=2)
# A run the engine cannot find or stop for this long does not hold back the deletion of the files.
_STOP_RUNS_LIMIT = timedelta(hours=1)


async def clean_deleted_cases(_input: None, _ctx: Context) -> None:
    """Stop the runs of deleted cases, then remove their files."""
    async with db.system_session() as session:
        claimed = await SqlCoreStore(session).cases.claim_deleted_cases(limit=10)
    for case in claimed:
        try:
            await _clean_deleted_case(case)
        except Exception as exc:  # noqa: BLE001 - the next minute retries; one case never blocks another
            log.warning("deleted_case_pending", case_id=case.case_id, reason=type(exc).__name__)


async def _clean_deleted_case(case: DeletedCase) -> None:
    """One step a minute: stop the runs, let their last writes land, delete the files."""
    now = datetime.now(UTC)
    stopped = all([await _stop_run(run_id) for run_id in case.hatchet_run_ids])
    if not stopped and now - case.deleted_at < _STOP_RUNS_LIMIT:
        return
    if case.runs_stopped_at is None:
        async with db.system_session() as session:
            await SqlCoreStore(session).cases.record_runs_stopped(case.case_id)
        return
    if now - case.runs_stopped_at < _FILES_SETTLE:
        return
    storage = get_case_storage()
    files = sum([await storage.delete_prefix(prefix) for prefix in case.file_prefixes])
    for item in case.other_files:
        await storage.delete(str(item["key"]), bucket=item["bucket"])
        files += 1
    async with db.system_session() as session:
        await SqlCoreStore(session).cases.finish_deleted_case(case.case_id, files=files)
    log.info("deleted_case_cleaned", case_id=case.case_id, files=files, runs_stopped=stopped)


async def _stop_run(run_id: str) -> bool:
    """Cancel a run and the runs it started; True once it is over."""
    runs = hatchet().runs
    try:
        async with asyncio.timeout(5):
            if await runs.aio_get_status(run_id) in ("FAILED", "CANCELLED", "COMPLETED"):
                await cancel_started_runs(runs, run_id)
                return True
            await runs.aio_cancel(run_id)
    except Exception as exc:  # noqa: BLE001 - retried every minute, up to _STOP_RUNS_LIMIT
        log.warning("deleted_case_run_pending", hatchet_run_id=run_id, reason=type(exc).__name__)
    return False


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
    reconcile = client.task(
        name="core.pipeline_reconciliation",
        on_crons=["* * * * *"],
        execution_timeout=timedelta(seconds=50),
        concurrency=_single_run("core-pipeline-reconciliation"),
        desired_worker_labels=_CORE_POOL,
    )(reconcile_runs)
    clean = client.task(
        name="core.clean_deleted_cases",
        on_crons=["* * * * *"],
        execution_timeout=timedelta(minutes=5),
        concurrency=_single_run("core-clean-deleted-cases"),
        desired_worker_labels=_CORE_POOL,
    )(clean_deleted_cases)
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
    # Older workers would silently discard the deferred evidence field.
    record_fraud = client.task(
        name="core.finalize_fraud_stage",
        input_validator=PipelineStageRecord,
        execution_timeout=timedelta(seconds=60),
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

    run_budget = timedelta(hours=settings.approval_sla_hours + 1)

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
        approval_sla = timedelta(hours=input.approval_sla_hours or settings.approval_sla_hours)
        deadline = await ctx.aio_now() + approval_sla + timedelta(hours=1)
        agents = DeadlineInvoker(invoker, ctx, deadline)

        pipeline_id = input.pipeline_run_id
        account_id = input.case.account_id

        async def set_status(
            status: PipelineStatus,
            *,
            error: str | None = None,
            error_code: RunErrorCode | None = None,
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
                    error_code=error_code,
                    latest_approval_id=latest_approval_id,
                ),
                child_key=f"status:{pipeline_id}:{status_step}",
            )
            return receipt.accepted

        async def save_stage(record: PipelineStageRecord) -> None:
            check_task_payload(record)
            persist = record_fraud if record.fraud_files else record_stage
            await persist.aio_run(
                record, child_key=f"stage_result:{pipeline_id}:{record.stage_index}"
            )

        async def begin_extraction(stage_index: int) -> bool:
            # Keep the dispatch-time check too. The credit child can itself queue.
            if input.approval_sla_hours is not None:
                await agents.check_deadline()
            receipt = await begin_credit_stage.aio_run(
                ExtractionCreditStart(
                    pipeline_id=pipeline_id, account_id=account_id, stage_index=stage_index
                ),
                child_key=f"credit:{pipeline_id}:{stage_index}",
            )
            return receipt.accepted

        async def finalize_idp_stage(payload: FinalizeIdpStageInput) -> FinalizeIdpStageOutput:
            check_task_payload(payload)
            return await finalize_idp.aio_run(
                payload, child_key=f"finalize_idp:{pipeline_id}:{payload.stage_index}"
            )

        async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
            # Run-owned checkpoints link atomically. A supplied manual review still needs linking.
            check_task_payload(request)
            initial_read_at = await ctx.aio_now()
            initial_state = await read_approval.aio_run(
                request, child_key=f"approval:{request.approval_id}:init"
            )
            if initial_state.status == "invalid":
                return initial_state
            if not initial_state.linked and not await set_status(
                "waiting_approval", latest_approval_id=request.approval_id
            ):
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
        with bind_log_context(
            pipeline_id=pipeline_id,
            case_id=input.case.case_id,
            account_id=account_id,
            workflow_run_id=getattr(ctx, "workflow_run_id", None),
        ):
            try:
                result = await execute_pipeline_stages(
                    input,
                    invoker=agents,
                    wait_for_approval=wait_for_approval,
                    record_stage=save_stage,
                    begin_extraction=begin_extraction,
                    finalize_idp_stage=finalize_idp_stage,
                )
            except Exception as exc:
                # Errors reach Bugsink only at error level. An expected outcome (refused documents,
                # a 4xx domain error, a passed deadline) stays a warning. Hatchet reports a
                # retryable failure itself after its last retry, but logs a non-retryable one at
                # info only, so an unexpected permanent failure is reported here.
                permanent = _is_permanent_error(exc)
                report = log.error if permanent and not _is_expected_failure(exc) else log.warning
                report("pipeline_failed", pipeline_id=pipeline_id, exc_info=exc)
                await set_status("failed", error=client_error(exc), error_code=failure_code(exc))
                if permanent:
                    raise NonRetryableError(str(exc)) from exc
                raise
            if result["status"] == "cancelled":
                return result
            status: PipelineStatus
            error_msg: str | None = None
            error_code: RunErrorCode | None = None
            if result["status"] == "completed":
                status = "done"
            elif result["status"] == "rejected":
                status = "rejected"
            else:
                status = "failed"
                error_msg = f"Pipeline ended with status: {result['status']}."
                error_code = "timed_out" if result["status"] == "timed_out" else "failed"
            await set_status(status, error=error_msg, error_code=error_code)
            return result

    @pipeline.on_failure_task(retries=2, execution_timeout=_DB_HELPER_TIMEOUT)
    async def on_pipeline_failure(input: PipelineTaskInput, ctx: Context) -> None:
        with bind_log_context(
            pipeline_id=input.pipeline_run_id,
            case_id=input.case.case_id,
            account_id=input.case.account_id,
            workflow_run_id=getattr(ctx, "workflow_run_id", None),
        ):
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
        record_fraud,
        begin_credit_stage,
        finalize_idp,
        upkeep,
        reconcile,
        clean,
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
