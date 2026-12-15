"""Hatchet durable event publisher, pipeline dispatcher, and child-task stub invoker."""

import asyncio
from functools import cache
from typing import Never

import structlog
from hatchet_sdk import Hatchet, IdempotencyCollisionError, Standalone
from hatchet_sdk.exceptions import FailedTaskRunExceptionGroup, TaskRunError
from pydantic import BaseModel

from repody_common.cancellation import cancel_started_runs, dispatch_label
from repody_common.contracts import (
    FRAUD_INSPECT_FILE_TASK,
    IDP_DOCUMENT_REFUSED_ERROR,
    IDP_EXTRACT_DOCUMENT_TASK,
    PIPELINE_WORKFLOW,
    FourEyesApprovalEvent,
    FraudInspectFileInput,
    FraudInspectFileOutput,
    IdpExtractDocumentInput,
    IdpExtractDocumentOutput,
)
from repody_core.domain.errors import DocumentsRefusedError, IncompleteExtractionError
from repody_core.schemas.pipelines import PipelineTaskInput
from repody_core.settings import get_settings

log = structlog.get_logger(__name__)

APPROVAL_DECIDED_EVENT = "approval:decided"


@cache
def hatchet() -> Hatchet:
    """Return the cached Hatchet client (reads ``HATCHET_CLIENT_*`` on first use)."""
    return Hatchet()


class HatchetEventPublisher:
    """Publish Four-Eyes decisions and dispatch durable multi-module pipelines."""

    async def publish_approval_decision(self, event: FourEyesApprovalEvent) -> None:
        if not get_settings().hatchet_enabled:
            # The caller acknowledges the outbox entry only on successful return.
            raise RuntimeError("Hatchet decision delivery is disabled.")
        await hatchet().events.aio_push(
            event_key=APPROVAL_DECIDED_EVENT,
            payload=event.model_dump(mode="json"),
            scope=event.approval_id,
        )
        log.info(
            "hatchet_approval_event_pushed",
            approval_id=event.approval_id,
            decision=event.decision,
        )

    async def dispatch_pipeline(self, task_input: PipelineTaskInput) -> str | None:
        if not get_settings().hatchet_enabled:
            return None
        stub = hatchet().stubs.workflow(
            name=PIPELINE_WORKFLOW,
            input_validator=PipelineTaskInput,
        )
        try:
            ref = await stub.aio_run(
                task_input, wait_for_result=False, additional_metadata=dispatch_label()
            )
        except IdempotencyCollisionError as exc:
            return exc.existing_run_external_id
        log.info(
            "hatchet_pipeline_dispatched",
            pipeline_run_id=task_input.pipeline_run_id,
            hatchet_run_id=ref.workflow_run_id,
        )
        return ref.workflow_run_id

    async def cancel_pipeline(self, hatchet_run_id: str) -> None:
        if not get_settings().hatchet_enabled:
            return
        runs = hatchet().runs
        await runs.aio_cancel(hatchet_run_id)
        await cancel_started_runs(runs, hatchet_run_id)
        log.info("hatchet_pipeline_cancelled", hatchet_run_id=hatchet_run_id)


class HatchetStageInvoker:
    """Run the IDP and Fraud Shield tasks through their typed stubs, one child run per file."""

    def __init__(self, client: Hatchet) -> None:
        self._extract_stub = client.stubs.task(
            name=IDP_EXTRACT_DOCUMENT_TASK,
            input_validator=IdpExtractDocumentInput,
            output_validator=IdpExtractDocumentOutput,
        )
        self._fraud_inspect_stub = client.stubs.task(
            name=FRAUD_INSPECT_FILE_TASK,
            input_validator=FraudInspectFileInput,
            output_validator=FraudInspectFileOutput,
        )

    async def extract_documents(
        self, documents: list[IdpExtractDocumentInput], *, stage_id: str
    ) -> list[IdpExtractDocumentOutput]:
        return await _run_each(self._extract_stub, documents, stage_id=stage_id)

    async def inspect_files(
        self, files: list[FraudInspectFileInput], *, stage_id: str
    ) -> list[FraudInspectFileOutput]:
        return await _run_each(self._fraud_inspect_stub, files, stage_id=stage_id)


async def _run_each[I: (IdpExtractDocumentInput, FraudInspectFileInput), O: BaseModel](
    stub: Standalone[I, O], items: list[I], *, stage_id: str
) -> list[O]:
    """Run one child per file; if any fails, raise its error once the others have finished."""
    if not items:
        return []
    outcomes = await stub.aio_run_many(
        [
            stub.create_bulk_run_item(
                input=item,
                child_key=f"{stage_id}:{item.source.artifact_id}",
            )
            for item in items
        ],
        return_exceptions=True,
    )
    results: list[O] = []
    pages_processed = 0
    failed: list[tuple[str, BaseException]] = []
    for item, outcome in zip(items, outcomes, strict=True):
        if isinstance(outcome, asyncio.CancelledError):
            raise outcome
        if isinstance(outcome, BaseException):
            failed.append((item.source.artifact_id, outcome))
            continue
        if isinstance(item, IdpExtractDocumentInput):
            pages_processed += _validated_pages(item, outcome)
        results.append(outcome)
    if failed:
        log.warning(
            "stage_batch_partial_failure",
            task=stub.name,
            stage_id=stage_id,
            failed_artifacts=[artifact_id for artifact_id, _ in failed],
            succeeded=len(results),
        )
        if not isinstance(items[0], IdpExtractDocumentInput):
            raise failed[0][1]
        _raise_extraction_failure(failed, pages_processed, has_results=bool(results))
    return results


def _raise_extraction_failure(
    failed: list[tuple[str, BaseException]], pages_processed: int, *, has_results: bool
) -> Never:
    """A pre-read refusal must not hide a technical error for another document."""
    for _, error in failed:
        if refusal_reason(error) is None:
            if has_results:
                raise IncompleteExtractionError(pages_processed) from error
            raise error
    raise DocumentsRefusedError(
        refusal_reason(failed[0][1]) or "The document was refused.",
        pages_processed=pages_processed,
    )


def _validated_pages(item: IdpExtractDocumentInput, result: BaseModel) -> int:
    if not isinstance(result, IdpExtractDocumentOutput):
        raise ValueError("IDP returned an invalid extraction result.")
    result.validate_source(item.source.artifact_id)
    if item.page_limit is not None and result.pages_processed > item.page_limit:
        raise ValueError("IDP exceeded the document page limit.")
    return result.pages_processed


def task_errors(error: BaseException) -> list[TaskRunError]:
    """The child task errors a failed Hatchet run carries (none for any other exception)."""
    if isinstance(error, FailedTaskRunExceptionGroup):
        return list(error.exceptions)
    if isinstance(error, TaskRunError):
        return [error]
    return []


def refusal_reason(error: BaseException) -> str | None:
    """The IDP worker's reason when it refused a document before reading any page."""
    errors = task_errors(error)
    if errors and all(item.exc_type == IDP_DOCUMENT_REFUSED_ERROR for item in errors):
        return errors[0].exc.strip()
    return None
