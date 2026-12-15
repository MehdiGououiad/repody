"""Extract one document: inspect -> read with the model, and read the printed text -> check -> report.

Every document is inspected via ``render.inspect()`` before calling the GPU: locked PDFs, invalid
files, and documents exceeding ``IDP_INFERENCE_CONTEXT_TOKENS`` fail fast as permanent errors.
The printed text is read while the model works, so the check adds little time, and nothing that goes
wrong with it fails or repeats a paid extraction.
"""

import asyncio
import contextlib
import io
import json
import math
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import openai
import pypdfium2 as pdfium
import structlog

from repody_common.contracts import ExtractionMeta, IdpDocumentExtraction, ValueCheck
from repody_common.document_templates import DocumentDef
from repody_idp.extraction import client, nuextract, render, verify
from repody_idp.extraction.errors import (
    ModelRequestError,
    PermanentExtractionError,
    UnreadableDocumentError,
)
from repody_idp.extraction.fields import leaf_values, parse_answer
from repody_idp.extraction.source import Source, run_in_pool
from repody_idp.settings import IdpWorkerSettings, get_settings

log = structlog.get_logger(__name__)

MAX_TEXT_CHARS = 80_000
TRUNCATED = "The model's answer was cut off at its token limit, so its fields are not used."
TOKEN_PIXELS = 32 * 32
IMAGE_MIN_PIXELS = 1024 * 1024
IMAGE_MAX_PIXELS = 16_777_216
CHARS_PER_TOKEN = 3
# One thread: a cancelled coroutine cannot stop native code that is still working.
_RENDER_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="idp-render")
_TRANSIENT_4XX = frozenset({408, 429})


def _pages_reached(error: Exception, pages: int) -> int:
    if isinstance(error, openai.APIStatusError):
        return 0 if error.status_code < 500 else pages
    if isinstance(error, openai.APIConnectionError) and not isinstance(
        error, openai.APITimeoutError
    ):
        return 0
    return pages


def _is_non_retryable_model_error(error: Exception) -> bool:
    return (
        isinstance(error, openai.APIStatusError)
        and 400 <= error.status_code < 500
        and error.status_code not in _TRANSIENT_4XX
    )


def _request(
    doc: DocumentDef, cfg: IdpWorkerSettings, *, locale: str | None = None
) -> dict[str, Any]:
    model, max_tokens = cfg.inference_model, cfg.max_output_tokens
    if doc.schema_fields:
        return nuextract.structured_request(doc, model, max_tokens=max_tokens, locale=locale)
    return nuextract.markdown_request(model, max_tokens=max_tokens)


def _request_tokens(request: dict[str, Any], page_pixels: Sequence[int]) -> int:
    """Estimate total model context tokens: page images + prompt text + max output tokens."""
    images = sum(
        math.ceil(min(max(pixels, IMAGE_MIN_PIXELS), IMAGE_MAX_PIXELS) / TOKEN_PIXELS)
        for pixels in page_pixels
    )
    text = len(json.dumps([request["messages"], request["extra_body"]])) // CHARS_PER_TOKEN
    return images + text + request["max_tokens"]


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
        estimated = _request_tokens(request, info.page_pixels)
        if estimated > cfg.inference_context_tokens:
            raise UnreadableDocumentError(
                f"Document requires ~{estimated} tokens, exceeding the configured "
                f"{cfg.inference_context_tokens}-token model context limit."
            )
    return Source(data, info.mime, info.pages, min(info.pages, most))


async def _ask(source: Source, request: dict[str, Any]) -> client.Reply:
    """Send the rendered pages to the model."""
    try:
        parts = await run_in_pool(
            _RENDER_POOL,
            lambda stopped: nuextract.page_parts(
                source.data, source.mime, pages=source.pages_sent, stopped=stopped
            ),
        )
    except (OSError, SyntaxError, pdfium.PdfiumError) as error:
        raise UnreadableDocumentError(
            f"The document could not be decoded or rendered: {error}"
        ) from error
    message = {"role": "user", "content": parts}
    try:
        return await client.chat({**request, "messages": [*request["messages"][:-1], message]})
    except Exception as error:
        pages_sent = _pages_reached(error, len(parts))
        raise ModelRequestError(
            f"The model request failed ({pages_sent} pages sent): {error}",
            pages_sent=pages_sent,
            non_retryable=_is_non_retryable_model_error(error),
        ) from error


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
    if doc.schema_fields:
        text = verify.PrintedText()
        reading = asyncio.create_task(verify.read_printed(source, cfg.ocr_max_pages, text))
        try:
            reply = await _ask(source, request)
            answer, error = _parsed(reply)
            fields = leaf_values(doc.schema_fields, answer)
            if error is None:
                found = await verify.check(
                    doc.schema_fields, fields, source, text, reading, cfg.check_wait_seconds
                )
        finally:
            reading.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await reading
    else:
        reply = await _ask(source, request)
        error = TRUNCATED if reply.truncated else None
        if not reply.text:
            raise PermanentExtractionError("The model returned no Markdown for the document.")

    text_out = reply.text[:MAX_TEXT_CHARS] or None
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


def _parsed(reply: client.Reply) -> tuple[dict[str, Any], str | None]:
    return ({}, TRUNCATED) if reply.truncated else parse_answer(reply.text)
