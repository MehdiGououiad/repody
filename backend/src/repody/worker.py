"""The Hatchet worker: runs the runs and the maintenance cron (`python -m repody.worker`).

- Direct runs and per-document extraction share the Hatchet limits for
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
    EmptyModel,
    Hatchet,
)
from hatchet_sdk.runnables.workflow import BaseWorkflow
from pydantic import BaseModel

from repody.app import maintenance
from repody.app.execute import fail_unfinished, process_run
from repody.extraction import client
from repody.idp_tasks import (
    build_extract_document_tasks,
    idp_concurrency,
    idp_rate_limits,
)
from repody.infra import db, observability
from repody.infra.queue import MAINTENANCE_WORKFLOW, QUEUE_TIMEOUT, RUN_WORKFLOW, hatchet
from repody.settings import Settings, get_settings


class RunInput(BaseModel):
    run_id: str
    client_key: str
    account_id: str | None = None


def build_workflows(
    hatchet_client: Hatchet,
    settings: Settings | None = None,
) -> list[BaseWorkflow[Any]]:
    """Register IDP run, upkeep, and per-document work on ``hatchet_client``."""
    cfg = settings or get_settings()
    concurrency = idp_concurrency(cfg)
    rate_limits = idp_rate_limits(cfg)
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

    return [runs, upkeep, *build_extract_document_tasks(hatchet_client, cfg)]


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
