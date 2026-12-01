"""Hatchet durable orchestrator worker for ``repody_core`` (``pool=core``)."""

from collections.abc import AsyncGenerator
from datetime import timedelta
from typing import Any

import structlog
from hatchet_sdk import (
    ConcurrencyExpression,
    ConcurrencyLimitStrategy,
    DesiredWorkerLabel,
    DurableContext,
    EmptyModel,
    Hatchet,
    SleepCondition,
    UserEventCondition,
    or_,
)
from hatchet_sdk.runnables.workflow import Standalone, Workflow
from hatchet_sdk.types.idempotency import TTLBasedIdempotencyConfig
from sqlalchemy.exc import IntegrityError

from repody_core.app.pipelines import execute_pipeline_stages
from repody_core.infra import db
from repody_core.infra.queue import (
    APPROVAL_DECIDED_EVENT,
    PIPELINE_WORKFLOW,
    HatchetEventPublisher,
    HatchetStageInvoker,
    hatchet,
)
from repody_core.infra.repository import SqlCoreStore
from repody_core.schemas.cases import PipelineStatus
from repody_core.schemas.hashing import canonical_sha256
from repody_core.schemas.pipelines import (
    PipelineApprovalRequest,
    PipelineApprovalState,
    PipelineStatusUpdate,
    PipelineTaskInput,
)
from repody_core.settings import get_settings

log = structlog.get_logger(__name__)


async def lifespan() -> AsyncGenerator[None]:
    yield
    await db.get_engine().dispose()


async def recover_dispatches(_input: EmptyModel, _ctx: Any) -> None:
    async with db.get_session_factory()() as session:
        pending = await SqlCoreStore(session).pending_pipeline_dispatches(20)
    dispatcher = HatchetEventPublisher()
    for item in pending:
        pipeline_id = item.pipeline_run_id
        if pipeline_id is None:
            continue
        try:
            run_id = await dispatcher.dispatch_pipeline(item)
            if run_id:
                async with db.get_session_factory()() as session:
                    await SqlCoreStore(session).set_pipeline_hatchet_run(
                        pipeline_id=pipeline_id, hatchet_run_id=run_id
                    )
        except Exception:
            log.warning("pipeline_dispatch_still_pending", pipeline_id=item.pipeline_run_id)


async def read_pipeline_approval(
    input: PipelineApprovalRequest, _ctx: Any
) -> PipelineApprovalState:
    async with db.get_session_factory()() as session:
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


async def record_pipeline_status(input: PipelineStatusUpdate, _ctx: Any) -> None:
    async with db.get_session_factory()() as session:
        await SqlCoreStore(session).set_pipeline_status(input.pipeline_id, input.status)


# Re-read only if a decision event was lost (its push failed after the commit); a decision normally
# wakes the wait at once through its event.
APPROVAL_SAFETY_READ = timedelta(minutes=15)


async def wait_for_pipeline_approval(
    request: PipelineApprovalRequest,
    ctx: DurableContext,
    read_approval: Standalone[PipelineApprovalRequest, PipelineApprovalState],
    approval_sla: timedelta,
) -> PipelineApprovalState:
    """Wait durably for the checker's decision, until the approval deadline.

    Each round reads the committed state, then waits for the decision event. Events pushed since
    just before the read also count (``consider_events_since``), so a decision taken between the
    read and the wait is not missed.
    """
    deadline = await ctx.aio_now() + approval_sla
    attempt = 0
    while True:
        read_at = await ctx.aio_now()
        state = await read_approval.aio_run(
            request, child_key=f"approval:{request.approval_id}:{attempt}"
        )
        if state.status == "invalid":
            return state
        if state.status in ("approved", "rejected"):
            if state.checker_decided_at is None or state.checker_decided_at > deadline:
                return PipelineApprovalState(status="timed_out")
            return state
        remaining = deadline - await ctx.aio_now()
        if remaining <= timedelta():
            return PipelineApprovalState(status="timed_out")
        await ctx.aio_wait_for(
            f"four-eyes:{request.approval_id}:{attempt}",
            or_(
                SleepCondition(min(remaining, APPROVAL_SAFETY_READ)),
                UserEventCondition(
                    event_key=APPROVAL_DECIDED_EVENT,
                    scope=request.approval_id,
                    consider_events_since=read_at,
                ),
            ),
        )
        attempt += 1


def build_pipeline_workflows(
    client: Hatchet,
) -> tuple[
    Standalone[PipelineTaskInput, dict[str, Any]],
    Standalone[PipelineApprovalRequest, PipelineApprovalState],
    Standalone[PipelineStatusUpdate, None],
    Workflow[EmptyModel],
]:
    """Keep database operations in children of the durable pipeline."""
    settings = get_settings()
    invoker = HatchetStageInvoker(client)
    core_pool = [DesiredWorkerLabel(key="pool", value="core", required=True)]
    upkeep = client.workflow(
        name="core.pipeline_dispatch_recovery",
        on_crons=["* * * * *"],
        concurrency=ConcurrencyExpression(
            expression="'core-pipeline-dispatch'",
            max_runs=1,
            limit_strategy=ConcurrencyLimitStrategy.CANCEL_NEWEST,
        ),
    )

    upkeep.task(execution_timeout=timedelta(seconds=50), desired_worker_labels=core_pool)(
        recover_dispatches
    )
    read_approval = client.task(
        name="core.pipeline_approval",
        input_validator=PipelineApprovalRequest,
        desired_worker_labels=core_pool,
        retries=2,
    )(read_pipeline_approval)
    record_status = client.task(
        name="core.pipeline_status",
        input_validator=PipelineStatusUpdate,
        desired_worker_labels=core_pool,
        retries=2,
    )(record_pipeline_status)

    @client.durable_task(
        name=PIPELINE_WORKFLOW,
        input_validator=PipelineTaskInput,
        execution_timeout=timedelta(hours=settings.approval_sla_hours + 1),
        schedule_timeout=timedelta(hours=1),
        desired_worker_labels=core_pool,
        idempotency=TTLBasedIdempotencyConfig(
            key_expression="has(input.pipeline_run_id) && input.pipeline_run_id != null "
            "? input.pipeline_run_id : input.case.case_id",
            ttl=timedelta(days=7),
        ),
    )
    async def execute_pipeline(input: PipelineTaskInput, ctx: DurableContext) -> dict[str, Any]:
        async def set_status(status: PipelineStatus) -> None:
            if input.pipeline_run_id:
                await record_status.aio_run(
                    PipelineStatusUpdate(pipeline_id=input.pipeline_run_id, status=status)
                )

        async def wait_for_approval(request: PipelineApprovalRequest) -> PipelineApprovalState:
            await set_status("waiting_approval")
            state = await wait_for_pipeline_approval(
                request, ctx, read_approval, timedelta(hours=settings.approval_sla_hours)
            )
            if state.status == "approved":
                await set_status("running")
            return state

        await set_status("running")
        try:
            result = await execute_pipeline_stages(
                input, invoker=invoker, wait_for_approval=wait_for_approval
            )
        except Exception:
            await set_status("failed")
            raise
        status: PipelineStatus
        if result["status"] == "completed":
            status = "done"
        elif result["status"] in ("short_circuited", "rejected"):
            status = "rejected"
        else:
            status = "failed"
        await set_status(status)
        return result

    return execute_pipeline, read_approval, record_status, upkeep


def main() -> None:
    """Start the ``pool=core`` Hatchet worker."""
    settings = get_settings()
    client = hatchet()
    worker = client.worker(
        "repody-core-worker",
        slots=settings.worker_concurrency,
        durable_slots=settings.worker_concurrency,
        labels={"pool": "core"},
        workflows=list(build_pipeline_workflows(client)),
        lifespan=lifespan,
    )
    worker.start()


if __name__ == "__main__":
    main()
