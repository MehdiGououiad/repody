"""Hatchet durable event publisher, pipeline dispatcher, and child-task stub invoker."""

from functools import cache

import structlog
from hatchet_sdk import DesiredWorkerLabel, Hatchet
from hatchet_sdk.exceptions import IdempotencyCollisionError
from hatchet_sdk.runnables.workflow import Standalone

from repody_common.contracts import (
    FRAUD_POST_VERIFY_TASK as FRAUD_POST_VERIFY_TASK,
)
from repody_common.contracts import (
    FRAUD_PRE_CHECK_TASK as FRAUD_PRE_CHECK_TASK,
)
from repody_common.contracts import (
    FRAUD_SCAN_TASK as FRAUD_SCAN_TASK,
)
from repody_common.contracts import (
    IDP_CAPPED_EXTRACT_TASK,
    IDP_EXTRACT_DOCUMENT_TASK,
    FourEyesApprovalEvent,
    FraudPostVerifyInput,
    FraudPostVerifyOutput,
    FraudPreCheckInput,
    FraudPreCheckOutput,
    FraudScanInput,
    FraudScanOutput,
    IdpCappedExtractDocumentInput,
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
CREDIT_ADMISSION_LABEL = "core-credit-reservations"


@cache
def hatchet() -> Hatchet:
    """Return the cached Hatchet client (reads ``HATCHET_CLIENT_*`` on first use)."""
    return Hatchet()


class HatchetEventPublisher:
    """Publish Four-Eyes decisions and dispatch durable multi-module pipelines."""

    async def publish_approval_decision(self, event: FourEyesApprovalEvent) -> None:
        if not get_settings().hatchet_enabled:
            return
        await hatchet().event.aio_push(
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
        if task_input.idp_page_limit is not None:
            labels.append(DesiredWorkerLabel(key=CREDIT_ADMISSION_LABEL, value=1, required=True))
        try:
            ref = await stub.aio_run_no_wait(task_input, desired_worker_labels=labels)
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
        self._capped_extract_stub = client.stubs.task(
            name=IDP_CAPPED_EXTRACT_TASK,
            input_validator=IdpCappedExtractDocumentInput,
            output_validator=IdpExtractDocumentOutput,
        )
        self._fraud_pre_stub = client.stubs.task(
            name=FRAUD_PRE_CHECK_TASK,
            input_validator=FraudPreCheckInput,
            output_validator=FraudPreCheckOutput,
        )
        self._fraud_post_stub = client.stubs.task(
            name=FRAUD_POST_VERIFY_TASK,
            input_validator=FraudPostVerifyInput,
            output_validator=FraudPostVerifyOutput,
        )
        self._fraud_scan_stub = client.stubs.task(
            name=FRAUD_SCAN_TASK,
            input_validator=FraudScanInput,
            output_validator=FraudScanOutput,
        )

    async def extract_documents(
        self, documents: list[IdpExtractDocumentInput], *, stage_id: str | None
    ) -> list[IdpExtractDocumentOutput]:
        capped = [
            document
            for document in documents
            if isinstance(document, IdpCappedExtractDocumentInput)
        ]
        if capped:
            if len(capped) != len(documents):
                raise ValueError("A stage cannot mix capped and uncapped extraction.")
            return await self._extract_batch(self._capped_extract_stub, capped, stage_id)
        return await self._extract_batch(self._extract_stub, documents, stage_id)

    @staticmethod
    async def _extract_batch[T: IdpExtractDocumentInput](
        stub: Standalone[T, IdpExtractDocumentOutput], documents: list[T], stage_id: str | None
    ) -> list[IdpExtractDocumentOutput]:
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

    async def run_fraud_pre_check(self, payload: FraudPreCheckInput) -> FraudPreCheckOutput:
        return await self._fraud_pre_stub.aio_run(
            payload,
            wait_for_result=True,
            child_key=payload.stage_id,
            desired_worker_labels=[
                DesiredWorkerLabel(key="pool", value="fraud", required=True),
            ],
        )

    async def run_fraud_post_verify(self, payload: FraudPostVerifyInput) -> FraudPostVerifyOutput:
        return await self._fraud_post_stub.aio_run(
            payload,
            wait_for_result=True,
            child_key=payload.stage_id,
            desired_worker_labels=[
                DesiredWorkerLabel(key="pool", value="fraud", required=True),
            ],
        )

    async def run_fraud_scan(self, payload: FraudScanInput) -> FraudScanOutput:
        return await self._fraud_scan_stub.aio_run(
            payload,
            wait_for_result=True,
            child_key=payload.stage_id,
            desired_worker_labels=[
                DesiredWorkerLabel(key="pool", value="fraud", required=True),
            ],
        )
