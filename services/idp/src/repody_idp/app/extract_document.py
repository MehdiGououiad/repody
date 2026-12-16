"""The steps that extract one document and store an immutable JSON report.

The worker runs each step as its own Hatchet task (ADR 018). What one step leaves for the next is
personal data, so it goes through object storage under ``WORK_PREFIX``, never through a task's
payload.
"""

import asyncio
import hashlib
from datetime import timedelta

from pydantic import Field

from repody_common.contracts import (
    MAX_IDP_REPORT_BYTES,
    ArtifactRef,
    IdpExtractDocumentInput,
    IdpExtractDocumentOutput,
)
from repody_common.models import ApiModel
from repody_common.storage_keys import idp_report_prefix
from repody_idp.app.ports import ReportStorage
from repody_idp.extraction import pipeline, reader, verify
from repody_idp.extraction.errors import PermanentExtractionError, UnreadableDocumentError
from repody_idp.extraction.plan import Call, Plan
from repody_idp.settings import get_settings

WORK_PREFIX = "idp-work/"
# Longer than a run can last: a step that is retried still finds what the others left.
WORK_KEPT = timedelta(days=1)


class UnconfirmedReportError(Exception):
    """Inference completed but the report could not be verified in object storage."""


class StepInput(ApiModel):
    """One document being extracted. ``run_id`` names its folder under ``WORK_PREFIX``."""

    account_id: str | None  # groups the tasks by account (repody_common.fairness)
    run_id: str
    document: IdpExtractDocumentInput


class PlannedInput(StepInput):
    plan: Plan


class ReadInput(PlannedInput):
    call: Call


class ReadOutput(ApiModel):
    cut_off: bool


class PrintedOutput(ApiModel):
    complete: bool


class FinishInput(PlannedInput):
    calls: list[Call] = Field(min_length=1)
    has_printed_text: bool


def _key(step: StepInput, name: str) -> str:
    return f"{WORK_PREFIX}{step.run_id}/{name}.json"


async def plan_document(payload: IdpExtractDocumentInput, *, storage: ReportStorage) -> Plan:
    """Refuse a file that cannot be read, and decide how to read the others."""
    data = await _read_verified_source(storage, payload.source)
    return await pipeline.make_plan(
        payload.template, data, page_limit=payload.page_limit, locale=payload.locale
    )


async def read_part(step: ReadInput, *, storage: ReportStorage) -> ReadOutput:
    """One model request."""
    data = await _read_verified_source(storage, step.document.source)
    answer = await reader.read(
        step.document.template, data, step.plan, step.call, locale=step.document.locale
    )
    await _store(storage, _key(step, step.call.key), answer)
    return ReadOutput(cut_off=answer.cut_off)


async def read_printed_text(step: PlannedInput, *, storage: ReportStorage) -> PrintedOutput:
    """The independent reading of the same pages."""
    data = await _read_verified_source(storage, step.document.source)
    text = await verify.read_printed(data, step.plan)
    await _store(storage, _key(step, "printed-text"), text)
    return PrintedOutput(complete=text.complete)


async def finish_document(step: FinishInput, *, storage: ReportStorage) -> IdpExtractDocumentOutput:
    """Put the answers together, check them, and store the report."""
    answers = [
        (call, reader.Answer.model_validate_json(await storage.get_bytes(_key(step, call.key))))
        for call in step.calls
    ]
    printed = verify.PrintedText()
    if step.has_printed_text:
        printed = verify.PrintedText.model_validate_json(
            await storage.get_bytes(_key(step, "printed-text"))
        )
    template, source = step.document.template, step.document.source
    result = await asyncio.to_thread(pipeline.finish, template, step.plan, answers, printed)
    meta = result.meta
    encoded = result.model_dump_json().encode()
    if len(encoded) > MAX_IDP_REPORT_BYTES:
        raise PermanentExtractionError("The extraction report exceeds the 2 MiB report limit.")
    digest = hashlib.sha256(encoded).hexdigest()
    artifact_id = hashlib.sha256(f"{source.artifact_id}:{digest}".encode()).hexdigest()
    key = f"{idp_report_prefix(source.artifact_id)}{digest}.json"
    bucket = await _store_report(storage, key, encoded)
    return IdpExtractDocumentOutput(
        report=ArtifactRef(
            artifact_id=f"idp-{artifact_id}",
            module="idp",
            kind="json_report",
            storage_key=key,
            sha256=digest,
            mime_type="application/json",
            byte_size=len(encoded),
            bucket=bucket,
            source_artifact_id=source.artifact_id,
        ),
        pages_processed=meta.pages_sent,
        requires_review=(
            meta.error is not None
            or meta.other_kind is not None
            # Its values mix invoices that each need their own case.
            or meta.invoice_count is not None
            # Pages past the page limit were never read: a value there comes back empty.
            or meta.pages_sent < meta.pages_rendered
            or bool(result.unconfirmed)
            or (bool(template.schema_fields) and meta.fields_extracted == 0)
        ),
    )


async def clear_work(*, storage: ReportStorage) -> int:
    """Delete what the steps of finished, failed and cancelled runs left behind."""
    return await storage.delete_older_than(WORK_PREFIX, WORK_KEPT)


async def _store(storage: ReportStorage, key: str, left: ApiModel) -> None:
    await storage.put_bytes(key, left.model_dump_json().encode(), "application/json")


async def _store_report(storage: ReportStorage, key: str, encoded: bytes) -> str:
    """Store the report, and believe a failed write only when the object is not there."""
    try:
        return await storage.put_bytes(key, encoded, "application/json")
    except Exception as write_error:  # noqa: BLE001 - checked against what is stored
        # The storage SDK has already retried. A timeout can follow a successful write.
        try:
            stored = await storage.get_bytes(key, bucket=storage.bucket, max_bytes=len(encoded))
        except Exception as read_error:  # noqa: BLE001 - expose only exception types to Hatchet
            raise UnconfirmedReportError(
                type(write_error).__name__, type(read_error).__name__
            ) from None
        if stored != encoded:
            raise UnconfirmedReportError(type(write_error).__name__, "content_mismatch") from None
        return storage.bucket


async def _read_verified_source(storage: ReportStorage, source: ArtifactRef) -> bytes:
    max_bytes = get_settings().max_upload_bytes
    if source.kind != "source_document":
        raise UnreadableDocumentError("Extraction requires a source document.")
    if source.byte_size > max_bytes:
        raise UnreadableDocumentError("Source document exceeds the maximum upload size limit.")
    data = await storage.get_bytes(source.storage_key, bucket=source.bucket, max_bytes=max_bytes)
    if hashlib.sha256(data).hexdigest().lower() != source.sha256.lower():
        raise UnreadableDocumentError(f"Source artifact {source.artifact_id} SHA-256 mismatch.")
    return data
