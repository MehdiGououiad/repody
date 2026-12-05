"""Extract a single source using the supplied template and return an immutable report."""

import hashlib
import io

from repody_common.contracts import (
    MAX_IDP_REPORT_BYTES,
    ArtifactRef,
    IdpCappedExtractDocumentInput,
    IdpDocumentExtraction,
    IdpExtractDocumentInput,
    IdpExtractDocumentOutput,
)

from repody.app.errors import AppError
from repody.app.source_documents import read_verified_source
from repody.extraction.pipeline import PageLimitError, document_slots, extract
from repody.infra.storage import get_store
from repody.settings import get_settings


async def extract_source_document(payload: IdpExtractDocumentInput) -> IdpExtractDocumentOutput:
    settings = get_settings()
    source = payload.source
    store = get_store()
    async with document_slots():
        data = await read_verified_source(store, source, max_bytes=settings.max_upload_bytes)
        page_limit = (
            payload.page_limit if isinstance(payload, IdpCappedExtractDocumentInput) else None
        )
        try:
            fields, meta = await extract(
                payload.template, data, source.mime_type, page_limit=page_limit
            )
        except PageLimitError as exc:
            raise AppError(422, str(exc)) from exc
        result = IdpDocumentExtraction(
            fields={field.key: field.value for field in fields}, meta=meta
        )
        encoded = result.model_dump_json().encode()
        if len(encoded) > MAX_IDP_REPORT_BYTES:
            raise AppError(422, "The extraction report exceeds the 2 MiB report limit.")
        digest = hashlib.sha256(encoded).hexdigest()
        artifact_id = hashlib.sha256(f"{source.artifact_id}:{digest}".encode()).hexdigest()
        key = f"idp-reports/{source.artifact_id}/{digest}.json"
        await store.put_file(key, io.BytesIO(encoded), "application/json")
        return IdpExtractDocumentOutput(
            report=ArtifactRef(
                artifact_id=f"idp-{artifact_id}",
                module="idp",
                kind="json_report",
                storage_key=key,
                sha256=digest,
                mime_type="application/json",
                byte_size=len(encoded),
                bucket=settings.s3_bucket,
                source_artifact_id=source.artifact_id,
            ),
            pages_processed=meta.pages_sent,
            requires_review=(
                meta.error is not None
                or meta.second_read in ("disagreed", "failed")
                or (bool(payload.template.schema_fields) and meta.fields_extracted == 0)
            ),
        )
