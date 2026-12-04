"""Hatchet worker for the Fraud Shield agent pool (``pool=fraud``, ADR 014)."""

from datetime import timedelta
from typing import Any

from hatchet_sdk import (
    ConcurrencyExpression,
    ConcurrencyLimitStrategy,
    Context,
    DesiredWorkerLabel,
    Hatchet,
)
from hatchet_sdk.exceptions import NonRetryableException
from hatchet_sdk.runnables.workflow import BaseWorkflow, Standalone

from repody_common.contracts import (
    FraudPostVerifyInput,
    FraudPostVerifyOutput,
    FraudPreCheckInput,
    FraudPreCheckOutput,
    FraudScanInput,
    FraudScanOutput,
)
from repody_fraud.app.service import FraudService
from repody_fraud.infra.queue import (
    FRAUD_POST_VERIFY_TASK,
    FRAUD_PRE_CHECK_TASK,
    FRAUD_SCAN_TASK,
    hatchet,
)
from repody_fraud.infra.storage import get_s3_storage
from repody_fraud.schemas.errors import ValidationError
from repody_fraud.settings import get_settings

# A case's files are checked one after another, each in a sandbox bounded at about two minutes.
# Shutdown grace (compose stop_grace_period, Helm terminationGracePeriodSeconds) stays above this,
# so a deploy lets a running scan finish; a normal scan takes seconds, so draining is quick.
_TASK_TIMEOUT = timedelta(minutes=10)
_FRAUD_POOL = [DesiredWorkerLabel(key="pool", value="fraud", required=True)]
_FRAUD_ACCOUNT_LIMIT = [
    ConcurrencyExpression(
        expression=(
            "has(input.case.account_id) && input.case.account_id != null "
            "&& input.case.account_id != '' ? 'account:' + input.case.account_id : 'system'"
        ),
        max_runs=1,
        limit_strategy=ConcurrencyLimitStrategy.GROUP_ROUND_ROBIN,
        name="repody-fraud-per-account",
        is_tenant_scoped=True,
    )
]


def _service() -> FraudService:
    return FraudService(storage=get_s3_storage())


def build_pre_check_workflow(
    client: Hatchet,
) -> Standalone[FraudPreCheckInput, FraudPreCheckOutput]:
    """Register ``fraud.pre_check``."""

    @client.task(
        name=FRAUD_PRE_CHECK_TASK,
        input_validator=FraudPreCheckInput,
        execution_timeout=_TASK_TIMEOUT,
        retries=2,
        backoff_factor=2.0,  # retries after 1s, then 2s: a storage blip clears
        backoff_max_seconds=30,
        desired_worker_labels=_FRAUD_POOL,
        concurrency=_FRAUD_ACCOUNT_LIMIT,
    )
    async def pre_check(input: FraudPreCheckInput, _ctx: Context) -> FraudPreCheckOutput:
        try:
            return await _service().run_pre_check(input)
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
        execution_timeout=_TASK_TIMEOUT,
        retries=2,
        backoff_factor=2.0,  # retries after 1s, then 2s: a storage blip clears
        backoff_max_seconds=30,
        desired_worker_labels=_FRAUD_POOL,
        concurrency=_FRAUD_ACCOUNT_LIMIT,
    )
    async def post_verify(input: FraudPostVerifyInput, _ctx: Context) -> FraudPostVerifyOutput:
        try:
            return await _service().run_post_verify(input)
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
        execution_timeout=_TASK_TIMEOUT,
        retries=2,
        backoff_factor=2.0,  # retries after 1s, then 2s: a storage blip clears
        backoff_max_seconds=30,
        desired_worker_labels=_FRAUD_POOL,
        concurrency=_FRAUD_ACCOUNT_LIMIT,
    )
    async def scan_case(input: FraudScanInput, _ctx: Context) -> FraudScanOutput:
        try:
            return await _service().run_scan(input)
        except ValidationError as exc:
            raise NonRetryableException(exc.detail) from exc

    return scan_case


def main() -> None:
    """Start the Fraud Shield Hatchet worker."""
    settings = get_settings()
    client = hatchet()
    workflows: list[BaseWorkflow[Any]] = [
        build_pre_check_workflow(client),
        build_post_verify_workflow(client),
        build_case_scan_workflow(client),
    ]
    worker = client.worker(
        "repody-fraud-worker",
        slots=settings.worker_concurrency,
        labels={"pool": "fraud"},
        workflows=workflows,
    )
    worker.start()


if __name__ == "__main__":
    main()
