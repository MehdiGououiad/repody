"""Hatchet worker for the stateless IDP extraction pool (``pool=idp``, ADR 002)."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from datetime import timedelta
from typing import Any

import structlog
from hatchet_sdk import (
    ConcurrencyStrategy,
    Context,
    DesiredWorkerLabel,
    DurableContext,
    Hatchet,
    NonRetryableError,
    RateLimit,
    Standalone,
    WorkerLabel,
)
from hatchet_sdk.exceptions import TaskRunError
from pydantic import BaseModel

from repody_common.contracts import (
    IDP_EXTRACT_DOCUMENT_TASK,
    IdpExtractDocumentInput,
    IdpExtractDocumentOutput,
)
from repody_common.fairness import account_group, at_most, per_account_concurrency
from repody_common.observability import bind_log_context, setup_observability
from repody_common.storage import (
    ObjectAccessDeniedError,
    ObjectBucketNotAllowedError,
    ObjectNotFoundError,
    ObjectTooLargeError,
    StorageUnavailableError,
)
from repody_idp.app.extract_document import (
    FinishInput,
    PlannedInput,
    PrintedOutput,
    ReadInput,
    ReadOutput,
    StepInput,
    UnconfirmedReportError,
    clear_work,
    finish_document,
    plan_document,
    read_part,
    read_printed_text,
)
from repody_idp.extraction import client as inference_client
from repody_idp.extraction.errors import (
    ModelRequestError,
    PermanentExtractionError,
    UnreadableDocumentError,
)
from repody_idp.extraction.plan import Call, Plan, in_rounds
from repody_idp.infra.storage import get_s3_storage
from repody_idp.settings import IdpWorkerSettings, get_settings

log = structlog.get_logger(__name__)

_IDP_POOL = [DesiredWorkerLabel(key="pool", value="idp", required=True)]
# Its steps can wait an hour each for a slot (IDP_QUEUE_TIMEOUT_MINUTES). It holds no worker slot.
_DOCUMENT_TIMEOUT = timedelta(hours=6)
# Their tasks only wait for steps, and hold no file. IDP_RUNS_IN_PROGRESS_PER_CLIENT is the limit.
_DOCUMENTS_WAITING = 100
_PERMANENT_STORAGE_ERRORS = (
    ObjectNotFoundError,
    ObjectAccessDeniedError,
    ObjectTooLargeError,
    ObjectBucketNotAllowedError,
)


def _idp_rate_limits(settings: IdpWorkerSettings) -> list[RateLimit] | None:
    if not settings.runs_per_minute_per_client:
        return None
    return [
        RateLimit(
            dynamic_key=account_group("repody-idp"),
            units=1,
            limit=settings.runs_per_minute_per_client,
            duration="MINUTE",
        )
    ]


class DocumentRefusedError(NonRetryableError):
    """The document was refused before any page reached the model; Core charges nothing for it.

    Core recognises it by its type name, ``IDP_DOCUMENT_REFUSED_ERROR``.
    """


class ReportWriteError(NonRetryableError):
    """The report could not be stored. Core recognises it by its name, ``IDP_REPORT_WRITE_ERROR``."""


@contextmanager
def _no_useless_retries() -> Generator[None]:
    """Hatchet runs a failed step again, unless the same step would fail the same way."""
    try:
        yield
    except UnreadableDocumentError as exc:
        raise DocumentRefusedError(exc.detail) from exc
    except PermanentExtractionError as exc:
        # Not the client's file (that is UnreadableDocumentError): ours to fix, so it goes to
        # Bugsink. Hatchet logs a non-retryable failure at info only.
        log.exception("extraction_failed_permanently", detail=exc.detail)
        raise NonRetryableError(exc.detail) from exc
    except ModelRequestError as exc:
        if exc.non_retryable:
            # The model refused the request itself (a 4xx): a configuration or contract fault.
            log.exception("model_request_refused", detail=exc.detail)
            raise NonRetryableError(exc.detail) from exc
        raise


@contextmanager
def _source_errors() -> Generator[None]:
    """A source file that is missing or not allowed is a refused document."""
    try:
        yield
    except _PERMANENT_STORAGE_ERRORS as exc:
        raise DocumentRefusedError(str(exc)) from exc


def _as_reported(error: TaskRunError) -> Exception:
    """A step's last failure, under the type name Core looks for."""
    match error.exc_type:
        case DocumentRefusedError.__name__:
            return DocumentRefusedError(error.exc)
        case UnconfirmedReportError.__name__:
            return ReportWriteError("The extraction report could not be verified.")
        case StorageUnavailableError.__name__:
            return StorageUnavailableError()
        case _:
            return NonRetryableError(f"{error.exc_type}: {error.exc}")


def _step_log(step: StepInput) -> AbstractContextManager[None]:
    return bind_log_context(
        account_id=step.account_id,
        artifact_id=step.document.source.artifact_id,
        workflow_run_id=step.run_id,
    )


def build_idp_workflows(
    hatchet_client: Hatchet, settings: IdpWorkerSettings
) -> list[Standalone[Any, Any]]:
    """``idp.extract_document.v1`` (one document), the steps it starts, and the clean-up.

    The document's task is durable and only starts steps
    (https://docs.hatchet.run/v1/child-spawning.md): Hatchet retries a failed step alone and keeps
    the others' results, across a restart of the worker too.
    """

    def step[I: BaseModel](
        name: str, input_validator: type[I], *, concurrency: list[ConcurrencyStrategy] | None = None
    ) -> Callable[[Callable[[I, Context], Awaitable[BaseModel]]], Standalone[I, Any]]:
        return hatchet_client.task(
            name=name,
            input_validator=input_validator,
            execution_timeout=timedelta(minutes=settings.run_timeout_minutes),
            schedule_timeout=timedelta(minutes=settings.queue_timeout_minutes),
            retries=3,
            backoff_factor=3.0,
            backoff_max=timedelta(seconds=60),
            desired_worker_labels=_IDP_POOL,
            concurrency=concurrency,
        )

    @step("idp.plan_document.v1", StepInput)
    async def plan_step(input: StepInput, _ctx: Context) -> Plan:
        with _step_log(input), _no_useless_retries(), _source_errors():
            return await plan_document(input.document, storage=get_s3_storage())

    # One account can use every model slot when nobody else waits, but is served in turn.
    @step(
        "idp.read_part.v1",
        ReadInput,
        concurrency=[
            *per_account_concurrency("repody-idp-model-per-client", settings.inference_concurrency),
            at_most("repody-idp-model", settings.inference_concurrency),
        ],
    )
    async def read_step(input: ReadInput, _ctx: Context) -> ReadOutput:
        with _step_log(input), _no_useless_retries(), _source_errors():
            return await read_part(input, storage=get_s3_storage())

    @step("idp.read_printed_text.v1", PlannedInput)
    async def printed_step(input: PlannedInput, _ctx: Context) -> PrintedOutput:
        with _step_log(input), _no_useless_retries(), _source_errors():
            return await read_printed_text(input, storage=get_s3_storage())

    @step("idp.finish_document.v1", FinishInput)
    async def finish_step(input: FinishInput, _ctx: Context) -> IdpExtractDocumentOutput:
        with _step_log(input), _no_useless_retries():
            return await finish_document(input, storage=get_s3_storage())

    @hatchet_client.durable_task(
        name=IDP_EXTRACT_DOCUMENT_TASK,
        input_validator=IdpExtractDocumentInput,
        execution_timeout=_DOCUMENT_TIMEOUT,
        schedule_timeout=timedelta(minutes=settings.queue_timeout_minutes),
        desired_worker_labels=_IDP_POOL,
        concurrency=per_account_concurrency(
            "repody-idp-per-client", settings.runs_in_progress_per_client
        ),
        rate_limits=_idp_rate_limits(settings),
    )
    async def extract_document(
        input: IdpExtractDocumentInput, ctx: DurableContext
    ) -> IdpExtractDocumentOutput:
        document = StepInput(
            account_id=input.account_id, run_id=ctx.workflow_run_id, document=input
        )
        with _step_log(document):
            try:
                return await _extract_in_steps(document)
            except TaskRunError as error:
                raise _as_reported(error) from error

    async def _extract_in_steps(document: StepInput) -> IdpExtractDocumentOutput:
        plan = await plan_step.aio_run(document, child_key="plan")
        planned = PlannedInput(**dict(document), plan=plan)

        async def read(calls: list[Call]) -> list[bool]:
            parts = await read_step.aio_run_many(
                [
                    read_step.create_bulk_run_item(
                        ReadInput(**dict(planned), call=call), child_key=f"read:{call.key}"
                    )
                    for call in calls
                ]
            )
            return [part.cut_off for part in parts]

        async def read_text() -> bool:
            """Nothing that goes wrong with the check fails a paid extraction."""
            if not document.document.template.schema_fields:
                return False
            try:
                await printed_step.aio_run(planned, child_key="printed")
            except TaskRunError as error:
                log.warning("printed_text_step_failed", reason=error.exc_type)
                return False
            return True

        calls, has_printed_text = await asyncio.gather(
            in_rounds(document.document.template, plan, read), read_text()
        )
        return await finish_step.aio_run(
            FinishInput(**dict(planned), calls=calls, has_printed_text=has_printed_text),
            child_key="finish",
        )

    @hatchet_client.task(
        name="idp.clear_work.v1",
        on_crons=["23 * * * *"],
        execution_timeout=timedelta(minutes=10),
        desired_worker_labels=_IDP_POOL,
        concurrency=at_most("repody-idp-clear-work", 1),
    )
    async def clear_step(_input: None, _ctx: Context) -> None:
        log.info("idp_work_cleared", objects=await clear_work(storage=get_s3_storage()))

    return [extract_document, plan_step, read_step, printed_step, finish_step, clear_step]


async def lifespan() -> AsyncGenerator[None]:
    """Ensure the IDP report bucket exists on startup and close HTTP pools on shutdown."""
    await get_s3_storage().ensure_bucket()
    try:
        yield
    finally:
        await inference_client.close()


def main() -> None:
    """Start the stateless ``pool=idp`` Hatchet worker."""
    settings = get_settings()
    setup_observability(
        settings.deployment_environment,
        log_json=settings.log_json,
        debug=settings.debug,
        quiet_health_paths=(),
    )
    client = Hatchet()
    worker = client.worker(
        "repody-idp-worker",
        # Model requests never keep the other steps from running.
        slots=settings.worker_concurrency + settings.inference_concurrency,
        durable_slots=_DOCUMENTS_WAITING,
        labels=[WorkerLabel(key="pool", value="idp")],
        workflows=[*build_idp_workflows(client, settings)],
        lifespan=lifespan,
    )
    worker.start()


if __name__ == "__main__":
    main()
