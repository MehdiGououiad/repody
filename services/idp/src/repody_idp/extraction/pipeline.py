"""Extract one document: inspect -> read with the model -> check against the printed text -> report.

Every document is inspected via ``render.inspect()`` before calling the GPU: locked PDFs, invalid
files, and documents exceeding ``IDP_INFERENCE_CONTEXT_TOKENS`` fail fast as permanent errors.
OCR reads while the model works, so the check adds little time, and nothing that goes wrong with it
fails or repeats a paid extraction.
"""

import asyncio
import contextlib
import io
import time
from dataclasses import replace
from typing import Any

import structlog

from repody_common.contracts import ExtractionMeta, IdpDocumentExtraction, ValueCheck
from repody_common.document_templates import DocumentDef
from repody_idp.extraction import nuextract, reader, render, verify
from repody_idp.extraction.errors import PermanentExtractionError, UnreadableDocumentError
from repody_idp.extraction.fields import leaf_values
from repody_idp.extraction.source import Source
from repody_idp.settings import IdpWorkerSettings, get_settings

log = structlog.get_logger(__name__)

MAX_TEXT_CHARS = 80_000


def _request(
    doc: DocumentDef, cfg: IdpWorkerSettings, *, locale: str | None = None
) -> dict[str, Any]:
    model, max_tokens = cfg.inference_model, cfg.max_output_tokens
    if doc.schema_fields:
        return nuextract.structured_request(doc, model, max_tokens=max_tokens, locale=locale)
    return nuextract.markdown_request(model, max_tokens=max_tokens)


def _inspect(
    request: dict[str, Any], data: bytes, *, page_limit: int | None, cfg: IdpWorkerSettings
) -> Source:
    """Validate source bytes, page limit, and context token budget before invoking the model."""
    most = min(cfg.max_pages_per_document, page_limit or cfg.max_pages_per_document)
    try:
        info = render.inspect(io.BytesIO(data), max_pages=most)
    except render.LockedPdfError as exc:
        raise UnreadableDocumentError(str(exc)) from exc
    if info is None or info.pages <= 0:
        raise UnreadableDocumentError(
            "The file could not be opened as a supported PDF, PNG, JPEG, or WebP document."
        )
    if cfg.inference_context_tokens is not None:
        estimated = reader.request_tokens(request, info.page_pixels)
        if estimated > cfg.inference_context_tokens:
            raise UnreadableDocumentError(
                f"Document requires ~{estimated} tokens, exceeding the configured "
                f"{cfg.inference_context_tokens}-token model context limit."
            )
    return Source(data, info.mime, info.pages, min(info.pages, most), info.page_pixels)


async def extract(
    doc: DocumentDef,
    data: bytes,
    *,
    page_limit: int | None = None,
    locale: str | None = None,
) -> IdpDocumentExtraction:
    """Read one document into its fields, the check of each value, and metadata.

    The bytes decide the file type (``render.inspect``), never a declared MIME type.
    """
    cfg = get_settings()
    started = time.perf_counter()
    request = _request(doc, cfg, locale=locale)
    source = await asyncio.to_thread(_inspect, request, data, page_limit=page_limit, cfg=cfg)

    fields: dict[str, Any] = {}
    found: dict[str, ValueCheck] = {}
    own = await asyncio.to_thread(verify.own_text, source)
    source = replace(source, turns=await verify.find_turns(source, own, cfg.ocr_max_pages))
    if doc.schema_fields:
        source = replace(source, texts=own.texts)
        text = verify.PrintedText()
        reading = asyncio.create_task(verify.read_printed(source, own, cfg.ocr_max_pages, text))
        try:
            answer = await reader.read_fields(doc, source, cfg, locale=locale)
            fields, error = leaf_values(doc.schema_fields, answer.data), answer.error
            found = await verify.check(
                doc.schema_fields, fields, text, reading, cfg.check_wait_seconds
            )
        finally:
            reading.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await reading
        answer_text = answer.text
    else:
        reply = await reader.ask(source, request, range(source.pages_sent))
        error = reader.TRUNCATED if reply.truncated else None
        if not reply.text:
            raise PermanentExtractionError("The model returned no Markdown for the document.")
        answer_text = reply.text

    text_out = answer_text[:MAX_TEXT_CHARS] or None
    meta = ExtractionMeta(
        extraction_ms=int((time.perf_counter() - started) * 1000),
        fields_extracted=sum(value is not None for value in fields.values()),
        pages_rendered=source.pages,
        pages_sent=source.pages_sent,
        raw_text=text_out if doc.schema_fields else None,
        markdown_text=None if doc.schema_fields else text_out,
        error=error,
    )
    result = IdpDocumentExtraction(fields=fields, checks=found, meta=meta)
    log.info(
        "document_extracted",
        document_type=doc.document_type,
        ms=meta.extraction_ms,
        fields=meta.fields_extracted,
        pages=meta.pages_sent,
        error=error,
        checked=len(found),
        unconfirmed=len(result.unconfirmed),
    )
    return result
