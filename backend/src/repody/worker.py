"""The Hatchet worker: runs the runs and the maintenance cron (`python -m repody.worker`).

- Direct runs, legacy Core stages, and per-document extraction share the Hatchet limits for
  an account. Tasks wait at most QUEUE_TIMEOUT and run at most AUDIT_RUN_TIMEOUT_MINUTES.
  An account starts at most AUDIT_RUNS_PER_MINUTE_PER_CLIENT a minute and has at most
  AUDIT_RUNS_IN_PROGRESS_PER_CLIENT in progress. Hatchet takes turns among the groups.
  Direct runs without an account keep their API key or user group. Core runs without an
  account use a separate group.
  When Hatchet gives up on it (a timeout, a cancellation), the failure task fails the run in our
  database. A task whose worker died is given to another worker, which starts the run over
  (repody.app.execute._claim).
- ``maintenance`` runs every minute (a Hatchet cron): it fails runs the queue lost, deletes runs
  past their retention and declined access requests past theirs.

The worker takes AUDIT_WORKER_CONCURRENCY runs at a time (Hatchet slots); scale it with replicas.
The client's connection comes from the HATCHET_CLIENT_* environment.
"""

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
    RateLimit,
    RateLimitDuration,
)
from hatchet_sdk.exceptions import NonRetryableException
from hatchet_sdk.runnables.workflow import BaseWorkflow
from pydantic import BaseModel
from repody_common.contracts import (
    IDP_EXTRACT_DOCUMENT_TASK,
    IDP_STAGE_TASK,
    IdpExtractDocumentInput,
    IdpExtractDocumentOutput,
    IdpStageInput,
    IdpStageOutput,
)

from repody.app import maintenance
from repody.app.errors import AppError
from repody.app.execute import fail_unfinished, process_run
from repody.app.extract_document import extract_source_document
from repody.app.lifecycle import QUEUE_TIMEOUT
from repody.app.stage import StageRunFailedError, execute_idp_stage
from repody.extraction import client
from repody.infra import db, observability
from repody.infra.queue import MAINTENANCE_WORKFLOW, RUN_WORKFLOW, hatchet
from repody.settings import Settings, get_settings

# All payload shapes must yield the same key for the same account. Inputs already queued by an
# older API lack account_id and use the existing caller grouping.
_IDP_GROUP = (
    "has(input.case) && input.case != null ? "
    "(has(input.case.account_id) && input.case.account_id != null && input.case.account_id != '' "
    "? 'repody-idp:account:' + input.case.account_id : 'repody-idp:core') : "
    "(has(input.account_id) && input.account_id != null && input.account_id != '' "
    "? 'repody-idp:account:' + input.account_id : "
    "(has(input.client_key) ? 'repody-idp:caller:' + input.client_key : 'repody-idp:core'))"
)
_NON_RETRYABLE_STATUSES = frozenset({402, 403, 404, 409, 413, 422})


class RunInput(BaseModel):
    run_id: str
    client_key: str
    account_id: str | None = None


def _idp_concurrency(settings: Settings) -> list[ConcurrencyExpression]:
    return [
        ConcurrencyExpression(
            expression=_IDP_GROUP,
            max_runs=settings.runs_in_progress_per_client,
            limit_strategy=ConcurrencyLimitStrategy.GROUP_ROUND_ROBIN,
            name="repody-idp-per-client",
            is_tenant_scoped=True,
        )
    ]


def _idp_rate_limits(settings: Settings) -> list[RateLimit] | None:
    if not settings.runs_per_minute_per_client:
        return None
    return [
        RateLimit(
            dynamic_key=_IDP_GROUP,
            units=1,
            limit=settings.runs_per_minute_per_client,
            duration=RateLimitDuration.MINUTE,
        )
    ]


def build_workflows(
    hatchet_client: Hatchet,
    settings: Settings | None = None,
) -> list[BaseWorkflow[Any]]:
    """Register IDP run, upkeep, and Core stage workflows on ``hatchet_client``."""
    cfg = settings or get_settings()
    concurrency = _idp_concurrency(cfg)
    rate_limits = _idp_rate_limits(cfg)
    timeout = timedelta(minutes=cfg.run_timeout_minutes)

    runs = hatchet_client.workflow(name=RUN_WORKFLOW, input_validator=RunInput)

    @runs.task(
        execution_timeout=timeout,
        schedule_timeout=QUEUE_TIMEOUT,
        retries=3,
        backoff_factor=3.0,
        backoff_max_seconds=60,
        concurrency=concurrency,
        rate_limits=rate_limits,
    )
    async def process(input: RunInput, _ctx: Context) -> None:
        await process_run(input.run_id)

    @runs.on_failure_task()
    async def failed(input: RunInput, _ctx: Context) -> None:
        await fail_unfinished(input.run_id)

    upkeep = hatchet_client.workflow(
        name=MAINTENANCE_WORKFLOW,
        on_crons=["* * * * *"],
        concurrency=ConcurrencyExpression(
            expression="'maintenance'",
            max_runs=1,
            limit_strategy=ConcurrencyLimitStrategy.CANCEL_NEWEST,
        ),
    )

    @upkeep.task(execution_timeout=timedelta(minutes=5))
    async def maintain(_input: EmptyModel, _ctx: Context) -> None:
        await maintenance.upkeep()

    @hatchet_client.task(
        name=IDP_STAGE_TASK,
        input_validator=IdpStageInput,
        execution_timeout=timeout,
        schedule_timeout=QUEUE_TIMEOUT,
        retries=3,
        backoff_factor=3.0,
        backoff_max_seconds=60,
        desired_worker_labels=[DesiredWorkerLabel(key="pool", value="idp", required=True)],
        concurrency=concurrency,
        rate_limits=rate_limits,
    )
    async def extract_and_validate(input: IdpStageInput, _ctx: Context) -> IdpStageOutput:
        """Process an IDP stage invoked by ``repody-core`` over Hatchet."""
        try:
            return await execute_idp_stage(input)
        except StageRunFailedError as exc:
            raise NonRetryableException(exc.detail) from exc
        except AppError as exc:
            if exc.status_code in _NON_RETRYABLE_STATUSES:
                raise NonRetryableException(exc.detail) from exc
            raise

    @hatchet_client.task(
        name=IDP_EXTRACT_DOCUMENT_TASK,
        input_validator=IdpExtractDocumentInput,
        execution_timeout=timeout,
        schedule_timeout=QUEUE_TIMEOUT,
        retries=3,
        backoff_factor=3.0,
        backoff_max_seconds=60,
        desired_worker_labels=[DesiredWorkerLabel(key="pool", value="idp", required=True)],
        concurrency=concurrency,
        rate_limits=rate_limits,
    )
    async def extract_document(
        input: IdpExtractDocumentInput, _ctx: Context
    ) -> IdpExtractDocumentOutput:
        try:
            return await extract_source_document(input)
        except AppError as exc:
            if exc.status_code in _NON_RETRYABLE_STATUSES:
                raise NonRetryableException(exc.detail) from exc
            raise

    return [runs, upkeep, extract_and_validate, extract_document]


async def lifespan() -> AsyncGenerator[None]:
    """Logging and error reporting at start; the model client and database pool at stop."""
    observability.setup()
    yield
    await client.close()
    await db.engine.dispose()


def main() -> None:
    cfg = get_settings()
    hatchet_client = hatchet()
    worker = hatchet_client.worker(
        "repody-worker",
        slots=cfg.worker_concurrency,
        labels={"pool": "idp"},
        workflows=build_workflows(hatchet_client, cfg),
        lifespan=lifespan,
    )
    worker.start()


if __name__ == "__main__":
    main()
