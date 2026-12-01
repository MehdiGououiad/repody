"""Submit, dispatch, and maintain durable standalone Fraud jobs."""

import asyncio
import hashlib
import json
from typing import Any

import structlog

from repody_common.ids import new_id
from repody_fraud.infra.job_repository import SqlFraudJobStore
from repody_fraud.infra.models import FraudJob
from repody_fraud.infra.queue import dispatch_scan, hatchet
from repody_fraud.infra.storage import S3ArtifactStorage
from repody_fraud.schemas.errors import FraudError, NotFoundError, ValidationError
from repody_fraud.schemas.jobs import ScanFile, ScanInput, ScanJobResponse, ScanTaskInput
from repody_fraud.schemas.policy import normalize_locale, resolve_document_type
from repody_fraud.settings import get_settings

log = structlog.get_logger(__name__)


def _input_key(job_id: str, index: int) -> str:
    return f"fraud-job-inputs/{job_id}/{index}"


def _status(job: FraudJob) -> ScanJobResponse:
    return ScanJobResponse(
        id=job.id,
        status=job.status,
        analysis_id=job.analysis_id,
        error=job.error,
        created_at=job.created_at,
    )


class FraudJobs:
    def __init__(self, store: SqlFraudJobStore, storage: S3ArtifactStorage) -> None:
        self._store = store
        self._storage = storage

    async def submit(
        self,
        *,
        files: list[tuple[str, bytes, str]],
        extracted_data: dict[str, Any] | None,
        account_id: str | None,
        case_id: str | None,
        document_type: str,
        locale: str | None = None,
        idempotency_key: str | None,
    ) -> ScanJobResponse:
        if not files and not extracted_data:
            raise ValidationError("Provide at least one file or extracted_data JSON.")
        if any(not raw for _, raw, _ in files):
            raise ValidationError("Uploaded documents must not be empty.")
        if not get_settings().hatchet_enabled:
            raise FraudError(503, "The Fraud scan queue is unavailable.")

        payload = ScanInput(
            files=[
                ScanFile(
                    filename=name,
                    mime_type=mime,
                    sha256=hashlib.sha256(raw).hexdigest(),
                    byte_size=len(raw),
                )
                for name, raw, mime in files
            ],
            extracted_data=extracted_data,
            case_id=case_id,
            document_type=resolve_document_type(document_type),
            locale=normalize_locale(locale),
        ).model_dump(mode="json")
        try:
            canonical = json.dumps(payload, sort_keys=True, allow_nan=False)
        except ValueError:
            raise ValidationError("extracted_data must contain valid JSON values.") from None
        digest = hashlib.sha256(canonical.encode()).hexdigest()
        tenant_key = hashlib.sha256(json.dumps(account_id).encode()).hexdigest()

        job_id = new_id("fjob")
        job = await self._store.create(
            job_id=job_id,
            account_id=account_id,
            tenant_key=tenant_key,
            key=idempotency_key,
            digest=digest,
            input_data=payload,
        )
        if job is None:
            existing = (
                await self._store.by_key(tenant_key, idempotency_key) if idempotency_key else None
            )
            if existing is None:
                raise RuntimeError("The conflicting Fraud job could not be read.")
            if existing.input_digest != digest:
                raise FraudError(
                    409, "This idempotency key was already used for different scan input."
                )
            return _status(existing)

        # Persist the source manifest before uploading so upkeep can clean up partial writes.
        try:
            for index, (_, raw, mime) in enumerate(files):
                await self._storage.put_bytes(_input_key(job_id, index), raw, mime)
        except Exception as exc:
            await self._store.finish_upload(job_id, failed=True)
            log.warning("fraud_scan_upload_failed", job_id=job_id, kind=type(exc).__name__)
            raise FraudError(503, "The scan upload could not be stored.") from None

        await self._store.finish_upload(job_id)
        accepted = _status(job)
        await self._dispatch(job)
        return accepted

    async def _dispatch(self, job: FraudJob) -> None:
        payload = ScanTaskInput(job_id=job.id, tenant_key=job.tenant_key)
        try:
            async with asyncio.timeout(2):
                run_id = await dispatch_scan(hatchet(), payload)
        except Exception as exc:
            log.warning("fraud_scan_dispatch_deferred", job_id=job.id, kind=type(exc).__name__)
            return
        await self._store.record_dispatch(job.id, run_id)
        current = await self._store.get(job.id, job.account_id)
        if current is not None and current.status == "cancelled":
            await self._cancel_run(job.id, run_id)

    async def get(self, job_id: str, account_id: str | None) -> ScanJobResponse:
        job = await self._store.get(job_id, account_id)
        if job is None:
            raise NotFoundError()
        return _status(job)

    async def cancel(self, job_id: str, account_id: str | None) -> ScanJobResponse:
        job = await self._store.cancel(job_id, account_id)
        if job is None:
            raise NotFoundError()
        if job.status == "cancelled" and job.hatchet_run_id:
            await self._cancel_run(job.id, job.hatchet_run_id)
        return _status(job)

    @staticmethod
    async def _cancel_run(job_id: str, run_id: str) -> None:
        try:
            async with asyncio.timeout(2):
                await hatchet().runs.aio_cancel(run_id)
        except Exception as exc:
            log.warning("fraud_scan_cancel_failed", job_id=job_id, kind=type(exc).__name__)

    async def load_input(self, job: FraudJob) -> tuple[ScanInput, list[tuple[str, bytes, str]]]:
        payload = ScanInput.model_validate(job.input_data)
        files: list[tuple[str, bytes, str]] = []
        remaining = get_settings().max_upload_bytes
        for index, item in enumerate(payload.files):
            data = await self._storage.get_bytes(
                _input_key(job.id, index), max_bytes=min(remaining, item.byte_size)
            )
            remaining -= len(data)
            if hashlib.sha256(data).hexdigest() != item.sha256:
                raise ValidationError("A stored scan document failed its integrity check.")
            files.append((item.filename, data, item.mime_type))
        return payload, files

    async def upkeep(self) -> None:
        await self._store.expire()
        for job in await self._store.pending_dispatch():
            await self._dispatch(job)
        for job in await self._store.pending_cleanup():
            try:
                payload = ScanInput.model_validate(job.input_data)
                for index in range(len(payload.files)):
                    await self._storage.delete(_input_key(job.id, index))
            except Exception as exc:
                log.warning(
                    "fraud_scan_input_cleanup_failed", job_id=job.id, kind=type(exc).__name__
                )
                continue
            await self._store.clear_input(job.id)

    async def clean_abandoned_evidence(self) -> None:
        for attempt_id in await self._store.abandoned_attempts():
            try:
                async with asyncio.timeout(3):
                    complete = await self._storage.delete_attempt_evidence(attempt_id)
            except Exception as exc:
                log.warning(
                    "fraud_scan_evidence_cleanup_failed",
                    attempt_id=attempt_id,
                    kind=type(exc).__name__,
                )
                complete = False
            await self._store.finish_evidence_cleanup(attempt_id, complete=complete)
