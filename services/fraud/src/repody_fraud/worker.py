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
from hatchet_sdk.exceptions import NonRetryableException
from hatchet_sdk.runnables.workflow import BaseWorkflow, Standalone, Workflow
from hatchet_sdk.types.idempotency import TTLBasedIdempotencyConfig
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.contracts import (
    FraudPostVerifyInput,
    FraudPostVerifyOutput,
    FraudPreCheckInput,
    FraudPreCheckOutput,
    FraudScanInput,
    FraudScanOutput,
)
from repody_fraud.app.jobs import FraudJobs
from repody_fraud.app.service import FraudService
from repody_fraud.infra import db
from repody_fraud.infra.job_repository import ScanAttemptLostError, SqlFraudJobStore
from repody_fraud.infra.queue import (
    FRAUD_POST_VERIFY_TASK,
    FRAUD_PRE_CHECK_TASK,
    FRAUD_SCAN_TASK,
    FRAUD_SCAN_UPKEEP,
    FRAUD_SCAN_WORKFLOW,
    hatchet,
)
from repody_fraud.infra.repository import SqlFraudStore
from repody_fraud.infra.storage import get_s3_storage
from repody_fraud.schemas.errors import ValidationError
from repody_fraud.schemas.jobs import SCAN_EXECUTION_TIMEOUT, ScanTaskInput
from repody_fraud.settings import get_settings

_FRAUD_POOL = [DesiredWorkerLabel(key="pool", value="fraud", required=True)]
# Shared per-account concurrency across pre-check, post-verify, and standalone scans.
_FRAUD_ACCOUNT_LIMIT = [
    ConcurrencyExpression(
        expression=(
            "has(input.case) ? "
            "(has(input.case.account_id) && input.case.account_id != null && input.case.account_id != '' "
            "? 'account:' + input.case.account_id : 'system') : "
            "'legacy:' + input.tenant_key"
        ),
        max_runs=1,
        limit_strategy=ConcurrencyLimitStrategy.GROUP_ROUND_ROBIN,
        name="repody-fraud-per-account",
        is_tenant_scoped=True,
    )
]


def _build_worker_service(session: AsyncSession, *, scan_job_id: str | None = None) -> FraudService:
    return FraudService(
        store=SqlFraudStore(session, scan_job_id=scan_job_id),
        storage=get_s3_storage(),
    )


def build_pre_check_workflow(
    client: Hatchet,
) -> Standalone[FraudPreCheckInput, FraudPreCheckOutput]:
    """Register ``fraud.pre_check``."""

    @client.task(
        name=FRAUD_PRE_CHECK_TASK,
        input_validator=FraudPreCheckInput,
        execution_timeout=timedelta(minutes=5),
        retries=2,
        desired_worker_labels=_FRAUD_POOL,
        concurrency=_FRAUD_ACCOUNT_LIMIT,
    )
    async def pre_check(input: FraudPreCheckInput, _ctx: Context) -> FraudPreCheckOutput:
        async with db.get_session_factory()() as session:
            service = _build_worker_service(session)
            try:
                return await service.run_pre_check(input)
            except ValidationError as exc:
                raise NonRetryableException(exc.detail) from exc

    return pre_check


def build_post_verify_workflow(
    client: Hatchet,
) -> Standalone[FraudPostVerifyInput, FraudPostVerifyOutput]:
    """Register ``fraud.post_verify``."""

    @client.task(
        name=FRAUD_POST_VERIFY_TASK,
        input_validator=FraudPostVerifyInput,
        execution_timeout=timedelta(minutes=10),
        retries=2,
        desired_worker_labels=_FRAUD_POOL,
        concurrency=_FRAUD_ACCOUNT_LIMIT,
    )
    async def post_verify(input: FraudPostVerifyInput, _ctx: Context) -> FraudPostVerifyOutput:
        async with db.get_session_factory()() as session:
            service = _build_worker_service(session)
            try:
                return await service.run_post_verify(input)
            except ValidationError as exc:
                raise NonRetryableException(exc.detail) from exc

    return post_verify


def build_case_scan_workflow(
    client: Hatchet,
) -> Standalone[FraudScanInput, FraudScanOutput]:
    """Register ``fraud.scan_case`` (single-pass full forensic scan invoked by Core)."""

    @client.task(
        name=FRAUD_SCAN_TASK,
        input_validator=FraudScanInput,
        execution_timeout=timedelta(minutes=10),
        retries=2,
        desired_worker_labels=_FRAUD_POOL,
        concurrency=_FRAUD_ACCOUNT_LIMIT,
    )
    async def scan_case(input: FraudScanInput, _ctx: Context) -> FraudScanOutput:
        async with db.get_session_factory()() as session:
            service = _build_worker_service(session)
            try:
                return await service.run_scan(input)
            except ValidationError as exc:
                raise NonRetryableException(exc.detail) from exc

    return scan_case


def build_scan_workflows(client: Hatchet) -> tuple[Workflow[ScanTaskInput], Workflow[EmptyModel]]:
    scan = client.workflow(
        name=FRAUD_SCAN_WORKFLOW,
        input_validator=ScanTaskInput,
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
        desired_worker_labels=_FRAUD_POOL,
        concurrency=_FRAUD_ACCOUNT_LIMIT,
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
                service = _build_worker_service(session, scan_job_id=job.id)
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

    @upkeep.task(execution_timeout=timedelta(seconds=50), desired_worker_labels=_FRAUD_POOL)
    async def maintain_scans(_input: EmptyModel, _ctx: Context) -> None:
        async with db.get_session_factory()() as session:
            await FraudJobs(SqlFraudJobStore(session), get_s3_storage()).upkeep()

    @upkeep.task(execution_timeout=timedelta(seconds=45), desired_worker_labels=_FRAUD_POOL)
    async def clean_attempt_evidence(_input: EmptyModel, _ctx: Context) -> None:
        async with db.get_session_factory()() as session:
            await FraudJobs(SqlFraudJobStore(session), get_s3_storage()).clean_abandoned_evidence()

    return scan, upkeep


async def lifespan() -> AsyncGenerator[None]:
    """Release worker database resources at shutdown."""
    try:
        yield
    finally:
        await db.get_engine().dispose()


def main() -> None:
    """Start the Fraud Shield Hatchet worker."""
    settings = get_settings()
    client = hatchet()
    workflows: list[BaseWorkflow[Any]] = [
        build_pre_check_workflow(client),
        build_post_verify_workflow(client),
        build_case_scan_workflow(client),
        *build_scan_workflows(client),
    ]
    worker = client.worker(
        "repody-fraud-worker",
        slots=settings.worker_concurrency,
        labels={"pool": "fraud"},
        workflows=workflows,
        lifespan=lifespan,
    )
    worker.start()


if __name__ == "__main__":
    main()
