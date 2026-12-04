"""Hatchet stage bridge: run IDP extraction and validation for a ``repody-core`` case."""

import hashlib
import io
import re
from collections import Counter
from collections.abc import Iterator
from typing import Any

from repody_common.contracts import ArtifactRef, IdpDocumentContext, IdpStageInput, IdpStageOutput
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from repody.app import execute, runs, workflows
from repody.app.errors import AppError
from repody.app.scope import own_workflow
from repody.infra import db
from repody.infra.models import Run, RunDocument
from repody.infra.storage import ObjectBucketNotAllowedError, ObjectTooLargeError, get_store
from repody.schemas.run import ExtractionMeta
from repody.settings import get_settings

_LOCALE_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")


class StageRunFailedError(AppError):
    """Terminal IDP run failure that Hatchet should not retry."""

    def __init__(self, detail: str) -> None:
        super().__init__(500, detail)


def _normalize_locale(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    normalized = raw.strip().replace("_", "-")
    if not normalized or len(normalized) > 35 or not _LOCALE_RE.match(normalized):
        return None
    return normalized


def _document_key(doc: RunDocument, type_counts: Counter[str]) -> str:
    if doc.document_type and type_counts[doc.document_type] == 1:
        return doc.document_type
    if doc.document_type:
        return f"{doc.document_type}_{doc.position}"
    return doc.document_id


def _keyed_documents(documents: list[RunDocument]) -> Iterator[tuple[str, RunDocument]]:
    """Keep every existing key mapped to the document callers already saw there.

    A generated name can match another document's literal type or ID. Give previously
    overwritten documents a free key without taking a name reserved for a later document.
    """
    type_counts = Counter(doc.document_type for doc in documents if doc.document_type)
    keys = [_document_key(doc, type_counts) for doc in documents]
    owners = dict(zip(keys, documents, strict=True))
    for key, doc in zip(keys, documents, strict=True):
        if owners[key] is not doc:
            key = doc.document_id
            suffix = 0
            while key in owners:
                suffix += 1
                key = f"{doc.document_id}_{suffix}"
            owners[key] = doc
        yield key, doc


def _flagged_field_keys(doc_key: str, doc: RunDocument) -> list[str]:
    prefix = f"{doc_key}." if doc_key else ""
    return [f"{prefix}{field.key}" for field in doc.fields if field.flagged]


def build_stage_output(run: Run, *, locale: str | None = None) -> IdpStageOutput:
    """Convert a completed ``Run`` (with documents and fields loaded) to ``IdpStageOutput``."""
    if run.status != "done" or run.outcome is None:
        raise StageRunFailedError(
            run.error or f"IDP run {run.id} finished with status {run.status}."
        )

    extracted_data: dict[str, Any] = {}
    document_context: dict[str, IdpDocumentContext] = {}
    flagged_fields: list[str] = []
    pages_processed = 0

    for doc_key, doc in _keyed_documents(run.documents):
        extracted_data[doc_key] = {field.key: field.value for field in doc.fields}
        meta = ExtractionMeta.model_validate(doc.extraction or {})
        pages_processed += meta.pages_sent
        document_context[doc_key] = IdpDocumentContext(
            document_type=doc.document_type or None,
            locale=locale,
            second_read=meta.second_read,
            unconfirmed_fields=sorted(meta.unconfirmed),
        )
        flagged_fields.extend(_flagged_field_keys(doc_key, doc))

    return IdpStageOutput(
        idp_run_id=run.id,
        outcome=run.outcome,
        extracted_data=extracted_data,
        document_context=document_context,
        flagged_fields=flagged_fields,
        pages_processed=pages_processed,
    )


async def _find_existing_run(
    client_key: str,
    idempotency_key: str,
) -> Run | None:
    async with db.session_factory() as session:
        return await session.scalar(
            select(Run)
            .where(Run.client_key == client_key, Run.idempotency_key == idempotency_key)
            .options(selectinload(Run.documents).selectinload(RunDocument.fields))
        )


async def _load_verified_uploads(artifacts: list[ArtifactRef]) -> list[runs.Upload]:
    settings = get_settings()
    if len(artifacts) > settings.max_upload_files:
        raise AppError(422, f"At most {settings.max_upload_files} files per run.")

    store = get_store()
    uploads: list[runs.Upload] = []
    remaining = settings.max_request_bytes
    for artifact in artifacts:
        limit = min(settings.max_upload_bytes, remaining)
        if artifact.byte_size > limit:
            raise AppError(413, "IDP stage documents exceed the upload size limit.")
        try:
            raw = await store.get(artifact.storage_key, bucket=artifact.bucket, max_bytes=limit)
        except ObjectTooLargeError as exc:
            raise AppError(413, "IDP stage documents exceed the upload size limit.") from exc
        except ObjectBucketNotAllowedError as exc:
            raise AppError(422, str(exc)) from exc
        remaining -= len(raw)
        digest = hashlib.sha256(raw).hexdigest().lower()
        if digest != artifact.sha256.lower():
            raise AppError(422, f"Artifact {artifact.artifact_id} SHA-256 mismatch.")
        file_name = artifact.storage_key.rsplit("/", 1)[-1] or artifact.artifact_id
        uploads.append(runs.Upload(file_name=file_name, file=io.BytesIO(raw), size=len(raw)))
    return uploads


async def execute_idp_stage(payload: IdpStageInput) -> IdpStageOutput:
    """Execute ``idp.extract_and_validate`` idempotently against immutable S3 artifacts."""
    account = payload.case.account_id
    locale = _normalize_locale(payload.case.input_payload.get("document_locale"))
    client_key = f"core:{account or 'system'}"
    idempotency_key = (
        f"core:stage:{payload.stage_id}"
        if payload.stage_id
        else f"core:{payload.case.case_id}:{payload.workflow_id}"
    )

    existing = await _find_existing_run(client_key, idempotency_key)
    if existing is not None:
        if existing.status == "done":
            return build_stage_output(existing, locale=locale or None)
        if existing.status == "failed":
            raise StageRunFailedError(existing.error or "IDP stage run failed.")
        run_id = existing.id
    else:
        source_artifacts = [
            a for a in (payload.artifacts or payload.case.artifacts) if a.kind == "source_document"
        ]
        if not source_artifacts:
            raise AppError(422, "IDP stage requires at least one source_document artifact.")

        async with db.session_factory() as session:
            wf = await workflows.find(session, payload.workflow_id, account=account)
            if wf is None:
                raise AppError(404, "Workflow not found.")
            own_workflow(wf, account)
            if wf.deployed_at is None:
                raise AppError(409, "Workflow is not deployed.")

        uploads = await _load_verified_uploads(source_artifacts)

        async with db.session_factory() as session:
            wf = await workflows.find(session, payload.workflow_id, account=account)
            if wf is None:
                raise AppError(404, "Workflow not found.")
            own_workflow(wf, account)
            if wf.deployed_at is None:
                raise AppError(409, "Workflow is not deployed.")
            run_id, _ = await runs.create_run(
                session,
                wf,
                source="api",
                uploads=uploads,
                slots=[],
                client_key=client_key,
                idempotency_key=idempotency_key,
            )

    try:
        await execute.process_run(run_id)
    except BaseException:
        await execute.fail_unfinished(run_id)
        raise

    async with db.session_factory() as session:
        completed = await session.scalar(
            select(Run)
            .where(Run.id == run_id)
            .options(selectinload(Run.documents).selectinload(RunDocument.fields))
        )
    if completed is None:
        raise StageRunFailedError(f"IDP run {run_id} disappeared after processing.")
    return build_stage_output(completed, locale=locale or None)
