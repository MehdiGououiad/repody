"""Hatchet worker for the Fraud Shield agent pool (``pool=fraud``, ADR 014)."""

from collections.abc import AsyncGenerator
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

from repody_common.contracts import FraudInspectFileInput, FraudInspectFileOutput
from repody_common.observability import setup_observability
from repody_common.storage import ObjectAccessDeniedError, ObjectNotFoundError
from repody_fraud.app.service import FraudService
from repody_fraud.infra.queue import FRAUD_INSPECT_FILE_TASK, hatchet
from repody_fraud.infra.storage import get_s3_storage
from repody_fraud.schemas.errors import ValidationError
from repody_fraud.settings import get_settings

# Each task inspects a single source file inside an isolated sandbox (~2 min wall budget).
_TASK_TIMEOUT = timedelta(minutes=3)
_FRAUD_POOL = [DesiredWorkerLabel(key="pool", value="fraud", required=True)]


def _service() -> FraudService:
    return FraudService(storage=get_s3_storage())


async def lifespan() -> AsyncGenerator[None]:
    """Ensure the Fraud preview bucket exists before accepting Hatchet tasks."""
    await get_s3_storage().ensure_bucket()
    yield


def build_inspect_file_workflow(
    client: Hatchet,
) -> Standalone[FraudInspectFileInput, FraudInspectFileOutput]:
    """Register ``fraud.inspect_file.v1`` (single-file stateless forensic inspection)."""
    settings = get_settings()
    concurrency = [
        ConcurrencyExpression(
            expression=(
                "has(input.account_id) && input.account_id != null "
                "&& input.account_id != '' ? 'account:' + input.account_id : 'system'"
            ),
            max_runs=settings.max_runs_per_account,
            limit_strategy=ConcurrencyLimitStrategy.GROUP_ROUND_ROBIN,
            name="repody-fraud-per-account",
            is_tenant_scoped=True,
        )
    ]

    @client.task(
        name=FRAUD_INSPECT_FILE_TASK,
        input_validator=FraudInspectFileInput,
        execution_timeout=_TASK_TIMEOUT,
        schedule_timeout=timedelta(minutes=60),
        retries=2,
        backoff_factor=2.0,  # retries after 1s, then 2s: a storage blip clears
        backoff_max_seconds=30,
        desired_worker_labels=_FRAUD_POOL,
        concurrency=concurrency,
    )
    async def inspect_file_task(
        input: FraudInspectFileInput, _ctx: Context
    ) -> FraudInspectFileOutput:
        try:
            return await _service().inspect(input)
        except (ValidationError, ObjectNotFoundError, ObjectAccessDeniedError) as exc:
            detail = exc.detail if isinstance(exc, ValidationError) else str(exc)
            raise NonRetryableException(detail) from exc

    return inspect_file_task


def main() -> None:
    """Start the Fraud Shield Hatchet worker."""
    settings = get_settings()
    setup_observability(
        settings.deployment_environment,
        log_json=settings.log_json,
        debug=settings.debug,
        quiet_health_paths=(),
    )
    client = hatchet()
    workflows: list[BaseWorkflow[Any]] = [build_inspect_file_workflow(client)]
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
