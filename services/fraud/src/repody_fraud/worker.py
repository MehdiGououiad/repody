"""Hatchet workers for the shared Fraud Shield pool."""

from collections.abc import AsyncGenerator
from datetime import timedelta
from typing import Any

from hatchet_sdk import (
    ConcurrencyExpression,
    ConcurrencyLimitStrategy,
    Context,
    DesiredWorkerLabel,
    EmptyModel,
    Hatchet,
)
from hatchet_sdk.runnables.workflow import BaseWorkflow, Standalone, Workflow
from hatchet_sdk.types.idempotency import TTLBasedIdempotencyConfig
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.contracts import (
    FraudPostVerifyInput,
    FraudPostVerifyOutput,
    FraudPreCheckInput,
    FraudPreCheckOutput,
)
from repody_fraud.app.jobs import FraudJobs
from repody_fraud.app.service import FraudService
from repody_fraud.composition import (
    build_service,
    init_model_detectors,
    reset_model_detectors,
)
from repody_fraud.infra import db
from repody_fraud.infra.job_repository import ScanAttemptLostError, SqlFraudJobStore
from repody_fraud.infra.model_registry import reset_model_registry
from repody_fraud.infra.queue import (
    FRAUD_POST_VERIFY_TASK,
    FRAUD_PRE_CHECK_TASK,
    FRAUD_SCAN_UPKEEP,
    FRAUD_SCAN_WORKFLOW,
    hatchet,
)
from repody_fraud.infra.repository import SqlFraudStore
from repody_fraud.infra.storage import get_s3_storage
from repody_fraud.schemas.errors import ValidationError
from repody_fraud.schemas.jobs import SCAN_EXECUTION_TIMEOUT, ScanTaskInput
from repody_fraud.settings import get_settings

_CPU_LABELS = [
    DesiredWorkerLabel(key="pool", value="fraud", required=True),
    DesiredWorkerLabel(key="accelerator", value="cpu", required=True),
]


def _build_worker_service(session: AsyncSession) -> FraudService:
    return build_service(store=SqlFraudStore(session), storage=get_s3_storage())


def build_pre_check_workflow(
    client: Hatchet,
) -> Standalone[FraudPreCheckInput, FraudPreCheckOutput]:
    """Register ``fraud.pre_check`` for the CPU worker."""

    @client.task(
        name=FRAUD_PRE_CHECK_TASK,
        input_validator=FraudPreCheckInput,
        execution_timeout=timedelta(minutes=5),
        retries=2,
        desired_worker_labels=_CPU_LABELS,
    )
    async def pre_check(input: FraudPreCheckInput, _ctx: Context) -> FraudPreCheckOutput:
        async with db.get_session_factory()() as session:
            service = _build_worker_service(session)
            return await service.run_pre_check(input)

    return pre_check


def build_post_verify_workflow(
    client: Hatchet,
) -> Standalone[FraudPostVerifyInput, FraudPostVerifyOutput]:
    """Register ``fraud.post_verify`` with a preference for GPU workers."""

    @client.task(
        name=FRAUD_POST_VERIFY_TASK,
        input_validator=FraudPostVerifyInput,
        execution_timeout=timedelta(minutes=10),
        retries=2,
        desired_worker_labels=[
            DesiredWorkerLabel(key="pool", value="fraud", required=True),
            DesiredWorkerLabel(key="accelerator", value="gpu", required=False, weight=100),
        ],
    )
    async def post_verify(input: FraudPostVerifyInput, _ctx: Context) -> FraudPostVerifyOutput:
        async with db.get_session_factory()() as session:
            service = _build_worker_service(session)
            return await service.run_post_verify(input)

    return post_verify


def build_scan_workflows(client: Hatchet) -> tuple[Workflow[ScanTaskInput], Workflow[EmptyModel]]:
    scan = client.workflow(
        name=FRAUD_SCAN_WORKFLOW,
        input_validator=ScanTaskInput,
        concurrency=ConcurrencyExpression(
            expression="input.tenant_key",
            max_runs=1,
            limit_strategy=ConcurrencyLimitStrategy.GROUP_ROUND_ROBIN,
        ),
        idempotency=TTLBasedIdempotencyConfig(
            key_expression="input.job_id",
            ttl=timedelta(days=1),
        ),
    )

    @scan.task(
        execution_timeout=SCAN_EXECUTION_TIMEOUT,
        schedule_timeout=timedelta(minutes=30),
        retries=2,
        backoff_factor=2.0,
        backoff_max_seconds=30,
        desired_worker_labels=_CPU_LABELS,
    )
    async def run_scan(input: ScanTaskInput, ctx: Context) -> None:
        try:
            async with db.get_session_factory()() as session:
                jobs = SqlFraudJobStore(session)
                job = await jobs.claim(input.job_id, ctx.workflow_run_id)
                if job is None:
                    return
                storage = get_s3_storage()
                payload, files = await FraudJobs(jobs, storage).load_input(job)
                service = build_service(
                    store=SqlFraudStore(session, scan_job_id=job.id),
                    storage=storage,
                )
                await service.run_standalone_analysis(
                    files=files,
                    extracted_data=payload.extracted_data,
                    account_id=job.account_id,
                    case_id=payload.case_id,
                    document_type=payload.document_type,
                    locale=payload.locale,
                    analysis_id=job.attempt_id,
                )
        except ScanAttemptLostError:
            return
        except ValidationError as exc:
            async with db.get_session_factory()() as session:
                await SqlFraudJobStore(session).fail(input.job_id, ctx.workflow_run_id, exc.detail)

    @scan.on_failure_task(retries=2)
    async def fail_scan(input: ScanTaskInput, ctx: Context) -> None:
        async with db.get_session_factory()() as session:
            await SqlFraudJobStore(session).fail(
                input.job_id, ctx.workflow_run_id, "The fraud scan could not finish."
            )

    upkeep = client.workflow(
        name=FRAUD_SCAN_UPKEEP,
        on_crons=["* * * * *"],
        concurrency=ConcurrencyExpression(
            expression="'fraud-scan-upkeep'",
            max_runs=1,
            limit_strategy=ConcurrencyLimitStrategy.CANCEL_NEWEST,
        ),
    )

    @upkeep.task(execution_timeout=timedelta(seconds=50), desired_worker_labels=_CPU_LABELS)
    async def maintain_scans(_input: EmptyModel, _ctx: Context) -> None:
        async with db.get_session_factory()() as session:
            await FraudJobs(SqlFraudJobStore(session), get_s3_storage()).upkeep()

    @upkeep.task(execution_timeout=timedelta(seconds=45), desired_worker_labels=_CPU_LABELS)
    async def clean_attempt_evidence(_input: EmptyModel, _ctx: Context) -> None:
        async with db.get_session_factory()() as session:
            await FraudJobs(SqlFraudJobStore(session), get_s3_storage()).clean_abandoned_evidence()

    return scan, upkeep


async def lifespan() -> AsyncGenerator[None]:
    """Initialize configured models and release worker resources at shutdown."""
    if get_settings().model_manifest_path:
        init_model_detectors()
    try:
        yield
    finally:
        reset_model_detectors()
        reset_model_registry()
        await db.get_engine().dispose()


def main() -> None:
    """Start the configured Fraud Shield Hatchet worker."""
    settings = get_settings()
    client = hatchet()
    pool = settings.worker_pool.strip().lower()

    post_verify = build_post_verify_workflow(client)
    if pool == "fraud-gpu":
        workflows: list[BaseWorkflow[Any]] = [post_verify]
        accelerator = "gpu"
        name = "repody-fraud-gpu-worker"
    else:
        workflows = [build_pre_check_workflow(client), post_verify, *build_scan_workflows(client)]
        accelerator = "cpu"
        name = "repody-fraud-cpu-worker" if pool == "fraud-cpu" else "repody-fraud-worker"

    worker = client.worker(
        name,
        slots=settings.worker_concurrency,
        labels={"pool": "fraud", "accelerator": accelerator},
        workflows=workflows,
        lifespan=lifespan,
    )
    worker.start()


if __name__ == "__main__":
    main()
