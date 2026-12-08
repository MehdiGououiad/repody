"""Hatchet durable event publisher, pipeline dispatcher, and child-task stub invoker."""

import asyncio
from functools import cache

import structlog
from hatchet_sdk import DesiredWorkerLabel, Hatchet
from hatchet_sdk.exceptions import IdempotencyCollisionError

from repody_common.contracts import (
    FRAUD_INSPECT_FILE_TASK as FRAUD_INSPECT_FILE_TASK,
)
from repody_common.contracts import (
    IDP_EXTRACT_DOCUMENT_TASK,
    FourEyesApprovalEvent,
    FraudInspectFileInput,
    FraudInspectFileOutput,
    IdpExtractDocumentInput,
    IdpExtractDocumentOutput,
)
from repody_common.contracts import (
    PIPELINE_WORKFLOW as PIPELINE_WORKFLOW,
)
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
            return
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
        labels = [DesiredWorkerLabel(key="pool", value="core", required=True)]
        try:
            ref = await stub.aio_run(
                task_input, wait_for_result=False, desired_worker_labels=labels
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
        await hatchet().runs.aio_cancel(hatchet_run_id)
        log.info("hatchet_pipeline_cancelled", hatchet_run_id=hatchet_run_id)


class HatchetStageInvoker:
    """Invoke remote IDP and Fraud Shield Hatchet tasks via official type-safe stubs."""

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
        self, documents: list[IdpExtractDocumentInput], *, stage_id: str | None
    ) -> list[IdpExtractDocumentOutput]:
        stub = self._extract_stub
        outcomes = await stub.aio_run_many(
            [
                stub.create_bulk_run_item(
                    input=document,
                    child_key=f"{stage_id}:{document.source.artifact_id}" if stage_id else None,
                    desired_worker_labels=[
                        DesiredWorkerLabel(key="pool", value="idp", required=True),
                    ],
                )
                for document in documents
            ],
            return_exceptions=True,
        )
        results: list[IdpExtractDocumentOutput] = []
        first_error: BaseException | None = None
        completed_pages = 0
        failed_artifacts: list[str] = []
        for document, item in zip(documents, outcomes, strict=True):
            if isinstance(item, asyncio.CancelledError):
                raise item
            if isinstance(item, BaseException):
                failed_artifacts.append(document.source.artifact_id)
                if first_error is None:
                    first_error = item
            else:
                completed_pages += item.pages_processed
                results.append(item)
        if first_error is not None:
            log.warning(
                "idp_extraction_batch_partial_failure",
                stage_id=stage_id,
                failed_artifacts=failed_artifacts,
                succeeded=len(results),
                completed_pages=completed_pages,
            )
            raise first_error
        return results

    async def inspect_files(
        self, files: list[FraudInspectFileInput], *, stage_id: str | None
    ) -> list[FraudInspectFileOutput]:
        if not files:
            return []
        outcomes = await self._fraud_inspect_stub.aio_run_many(
            [
                self._fraud_inspect_stub.create_bulk_run_item(
                    input=item,
                    child_key=f"{stage_id}:{item.source.artifact_id}" if stage_id else None,
                    desired_worker_labels=[
                        DesiredWorkerLabel(key="pool", value="fraud", required=True),
                    ],
                )
                for item in files
            ],
            return_exceptions=True,
        )
        results: list[FraudInspectFileOutput] = []
        first_error: BaseException | None = None
        failed_artifacts: list[str] = []
        for item, outcome in zip(files, outcomes, strict=True):
            if isinstance(outcome, asyncio.CancelledError):
                raise outcome
            if isinstance(outcome, BaseException):
                failed_artifacts.append(item.source.artifact_id)
                if first_error is None:
                    first_error = outcome
            else:
                results.append(outcome)
        if first_error is not None:
            log.warning(
                "fraud_inspection_batch_partial_failure",
                stage_id=stage_id,
                failed_artifacts=failed_artifacts,
                succeeded=len(results),
            )
            raise first_error
        return results
