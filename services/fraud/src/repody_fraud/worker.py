"""Hatchet worker for the Fraud Shield agent pool (``pool=fraud``, ADR 002)."""

from collections.abc import AsyncGenerator
from datetime import timedelta

from hatchet_sdk import (
    Context,
    DesiredWorkerLabel,
    Hatchet,
    NonRetryableError,
    Standalone,
    WorkerLabel,
)

from repody_common.contracts import (
    FRAUD_INSPECT_FILE_TASK,
    FraudInspectFileInput,
    FraudInspectFileOutput,
)
from repody_common.fairness import per_account_concurrency
from repody_common.observability import bind_log_context, setup_observability
from repody_common.storage import (
    ObjectAccessDeniedError,
    ObjectBucketNotAllowedError,
    ObjectNotFoundError,
    ObjectTooLargeError,
)
from repody_fraud.app.service import FraudService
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

    @client.task(
        name=FRAUD_INSPECT_FILE_TASK,
        input_validator=FraudInspectFileInput,
        execution_timeout=_TASK_TIMEOUT,
        schedule_timeout=timedelta(minutes=60),
        retries=2,
        backoff_factor=2.0,  # retries after 1s, then 2s: a storage blip clears
        backoff_max=timedelta(seconds=30),
        desired_worker_labels=_FRAUD_POOL,
        concurrency=per_account_concurrency(
            "repody-fraud-per-account", settings.max_runs_per_account
        ),
    )
    async def inspect_file_task(
        input: FraudInspectFileInput, ctx: Context
    ) -> FraudInspectFileOutput:
        with bind_log_context(
            account_id=input.account_id,
            artifact_id=input.source.artifact_id,
            workflow_run_id=getattr(ctx, "workflow_run_id", None),
        ):
            try:
                return await _service().inspect(input)
            except (
                ValidationError,
                ObjectNotFoundError,
                ObjectAccessDeniedError,
                ObjectTooLargeError,
                ObjectBucketNotAllowedError,
            ) as exc:
                detail = exc.detail if isinstance(exc, ValidationError) else str(exc)
                raise NonRetryableError(detail) from exc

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
    client = Hatchet()
    worker = client.worker(
        "repody-fraud-worker",
        slots=settings.worker_concurrency,
        labels=[WorkerLabel(key="pool", value="fraud")],
        workflows=[build_inspect_file_workflow(client)],
        lifespan=lifespan,
    )
    worker.start()


if __name__ == "__main__":
    main()
