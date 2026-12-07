"""Extract a single source document using the supplied template and store an immutable JSON report."""

import hashlib

from repody_common.contracts import (
    MAX_IDP_REPORT_BYTES,
    ArtifactRef,
    IdpCappedExtractDocumentInput,
    IdpDocumentExtraction,
    IdpExtractDocumentInput,
    IdpExtractDocumentOutput,
)
from repody_idp.app.ports import ReportStorage
from repody_idp.extraction.errors import PermanentExtractionError
from repody_idp.extraction.pipeline import document_slots, extract
from repody_idp.settings import get_settings


async def _read_verified_source(
    storage: ReportStorage, source: ArtifactRef, *, max_bytes: int
) -> bytes:
    if source.kind != "source_document":
        raise PermanentExtractionError("Extraction requires a source document.")
    if source.byte_size > max_bytes:
        raise PermanentExtractionError("Source document exceeds the maximum upload size limit.")
    data = await storage.get_bytes(source.storage_key, bucket=source.bucket, max_bytes=max_bytes)
    if hashlib.sha256(data).hexdigest().lower() != source.sha256.lower():
        raise PermanentExtractionError(f"Source artifact {source.artifact_id} SHA-256 mismatch.")
    return data


async def extract_source_document(
    payload: IdpExtractDocumentInput,
    *,
    storage: ReportStorage,
) -> IdpExtractDocumentOutput:
    """Download, verify, extract, and persist one document's immutable JSON report."""
    settings = get_settings()
    source = payload.source
    page_limit = payload.page_limit if isinstance(payload, IdpCappedExtractDocumentInput) else None

    async with document_slots():
        data = await _read_verified_source(storage, source, max_bytes=settings.max_upload_bytes)
        fields, meta = await extract(payload.template, data, page_limit=page_limit)
        result = IdpDocumentExtraction(
            fields={field.key: field.value for field in fields},
            meta=meta,
        )
        encoded = result.model_dump_json().encode()
        if len(encoded) > MAX_IDP_REPORT_BYTES:
            raise PermanentExtractionError("The extraction report exceeds the 2 MiB report limit.")
        digest = hashlib.sha256(encoded).hexdigest()
        artifact_id = hashlib.sha256(f"{source.artifact_id}:{digest}".encode()).hexdigest()
        key = f"idp-reports/{source.artifact_id}/{digest}.json"
        bucket = await storage.put_bytes(key, encoded, "application/json")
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
                or meta.second_read in ("disagreed", "failed")
                or (bool(payload.template.schema_fields) and meta.fields_extracted == 0)
            ),
        )
