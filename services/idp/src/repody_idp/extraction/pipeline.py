"""Extract one document: header inspection -> context check -> page render -> VLM -> fields/Markdown.

Every document is inspected via ``render.inspect()`` before calling the GPU: locked PDFs, invalid
files, and documents exceeding ``IDP_INFERENCE_CONTEXT_TOKENS`` fail fast as permanent errors.
"""

import asyncio
import collections
import contextlib
import io
import json
import math
import time
from collections.abc import AsyncGenerator, Sequence
from functools import cache
from typing import Any

import openai
import pypdfium2 as pdfium
import structlog
from pydantic import BaseModel

from repody_common.contracts import ExtractionMeta, SecondRead
from repody_common.document_templates import DocumentDef
from repody_idp.extraction import client, nuextract, render
from repody_idp.extraction.errors import (
    ModelRequestError,
    PermanentExtractionError,
    UnreadableDocumentError,
)
from repody_idp.extraction.fields import FieldValue, disagreements, leaf_values, parse_answer
from repody_idp.settings import IdpWorkerSettings, get_settings

log = structlog.get_logger(__name__)

MAX_TEXT_CHARS = 80_000
TRUNCATED = "The model's answer was cut off at its token limit, so its fields are not used."
SECOND_READ_AREA = 0.5
TOKEN_PIXELS = 32 * 32
IMAGE_MIN_PIXELS = 1024 * 1024
IMAGE_MAX_PIXELS = 16_777_216
CHARS_PER_TOKEN = 3
PAGES_IN_FLIGHT = 40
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


class _Answer(BaseModel):
    answer: str | None = None
    markdown: str | None = None
    truncated: bool = False
    pages_rendered: int = 0
    pages_sent: int = 0
    check: str | None = None
    check_failed: bool = False


def _reads_twice(doc: DocumentDef, mime: str, cfg: IdpWorkerSettings) -> bool:
    mode = cfg.second_read
    return bool(doc.schema_fields) and (mode == "all" or (mode == "images" and mime != render.PDF))


def _request(doc: DocumentDef, cfg: IdpWorkerSettings) -> dict[str, Any]:
    model, max_tokens = cfg.inference_model, cfg.max_output_tokens
    if doc.schema_fields:
        return nuextract.structured_request(doc, model, max_tokens=max_tokens)
    return nuextract.markdown_request(model, max_tokens=max_tokens)


def _request_tokens(request: dict[str, Any], page_pixels: Sequence[int]) -> int:
    """Estimate total model context tokens: page images + prompt text + max output tokens."""
    images = sum(
        math.ceil(min(max(pixels, IMAGE_MIN_PIXELS), IMAGE_MAX_PIXELS) / TOKEN_PIXELS)
        for pixels in page_pixels
    )
    text = len(json.dumps([request["messages"], request["extra_body"]])) // CHARS_PER_TOKEN
    return images + text + request["max_tokens"]


def _with_pages(request: dict[str, Any], parts: list[dict[str, Any]]) -> dict[str, Any]:
    return {**request, "messages": [*request["messages"][:-1], {"role": "user", "content": parts}]}


class _PageBudget:
    """FIFO semaphore counted in pages to bound total rendered PNG memory across tasks."""

    def __init__(self, pages: int) -> None:
        self.size = self.free = pages
        self._waiting: collections.deque[tuple[int, asyncio.Future[None]]] = collections.deque()

    def _wake(self) -> None:
        while self._waiting and self._waiting[0][0] <= self.free:
            pages, waiter = self._waiting.popleft()
            if not waiter.done():
                self.free -= pages
                waiter.set_result(None)

    @contextlib.asynccontextmanager
    async def hold(self, pages: int) -> AsyncGenerator[None]:
        pages = min(max(pages, 1), self.size)
        if not self._waiting and pages <= self.free:
            self.free -= pages
        else:
            waiter = asyncio.get_running_loop().create_future()
            self._waiting.append((pages, waiter))
            try:
                await waiter
            except asyncio.CancelledError:
                if waiter.done() and not waiter.cancelled():
                    self.free += pages
                    self._wake()
                else:
                    with contextlib.suppress(ValueError):
                        self._waiting.remove((pages, waiter))
                    self._wake()
                raise
        try:
            yield
        finally:
            self.free += pages
            self._wake()


@cache
def _page_budget() -> _PageBudget:
    return _PageBudget(PAGES_IN_FLIGHT)


def _inspect_and_validate(
    doc: DocumentDef,
    data: bytes,
    *,
    page_limit: int | None,
    cfg: IdpWorkerSettings,
) -> tuple[str, int, int]:
    """Validate source bytes, page limit, and context token budget before invoking the model."""
    effective_max = cfg.max_pages_per_document
    if page_limit is not None:
        effective_max = min(effective_max, page_limit)
    try:
        info = render.inspect(io.BytesIO(data), max_pages=effective_max)
    except render.LockedPdfError as exc:
        raise UnreadableDocumentError(str(exc)) from exc
    if info is None or info.pages <= 0:
        raise UnreadableDocumentError(
            "The file could not be opened as a supported PDF, PNG, JPEG, or WebP document."
        )
    pages_to_send = min(info.pages, effective_max)
    if cfg.inference_context_tokens is not None:
        estimated = _request_tokens(_request(doc, cfg), info.page_pixels[:pages_to_send])
        if estimated > cfg.inference_context_tokens:
            raise UnreadableDocumentError(
                f"Document requires ~{estimated} tokens, exceeding the configured "
                f"{cfg.inference_context_tokens}-token model context limit."
            )
    return info.mime, pages_to_send, effective_max


async def _check_read(
    request: dict[str, Any],
    data: bytes,
    mime: str,
    max_pages: int,
) -> client.Reply | None:
    """The second read's reply, or None when it failed (the first read stands, unconfirmed)."""
    try:
        parts, _ = await asyncio.to_thread(
            nuextract.page_parts, data, mime, max_pages=max_pages, area=SECOND_READ_AREA
        )
        return await client.chat(_with_pages(request, parts))
    except Exception:
        log.warning("second_read_failed", exc_info=True)
        return None


async def _render_and_ask(
    doc: DocumentDef,
    data: bytes,
    mime: str,
    request: dict[str, Any],
    max_pages: int,
    *,
    twice: bool,
) -> _Answer:
    try:
        parts, total = await asyncio.to_thread(
            nuextract.page_parts, data, mime, max_pages=max_pages
        )
    except (OSError, SyntaxError, pdfium.PdfiumError) as error:
        raise UnreadableDocumentError(
            f"The document could not be decoded or rendered: {error}"
        ) from error
    check_task = asyncio.create_task(_check_read(request, data, mime, max_pages)) if twice else None
    try:
        try:
            reply = await client.chat(_with_pages(request, parts))
        except Exception as error:
            pages_sent = _pages_reached(error, len(parts))
            raise ModelRequestError(
                f"The model request failed ({pages_sent} pages sent): {error}",
                pages_sent=pages_sent,
                non_retryable=_is_non_retryable_model_error(error),
            ) from error
        pages = {"pages_rendered": total, "pages_sent": len(parts), "truncated": reply.truncated}
        if doc.schema_fields:
            check = await check_task if check_task is not None else None
            usable = check is not None and not check.truncated
            return _Answer(
                answer=reply.text,
                check=check.text if check is not None and usable else None,
                check_failed=twice and not usable,
                **pages,
            )
        if not reply.text:
            raise PermanentExtractionError("The model returned no Markdown for the document.")
        return _Answer(markdown=reply.text[:MAX_TEXT_CHARS], **pages)
    finally:
        if check_task is not None and not check_task.done():
            check_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await check_task


async def extract(
    doc: DocumentDef,
    data: bytes,
    *,
    page_limit: int | None = None,
) -> tuple[list[FieldValue], ExtractionMeta]:
    """Inspect, render, and extract one document into leaf values and extraction metadata.

    The bytes decide the file type (``render.inspect``), never a declared MIME type.
    """
    cfg = get_settings()
    started = time.perf_counter()
    mime, pages_to_send, effective_max = await asyncio.to_thread(
        _inspect_and_validate, doc, data, page_limit=page_limit, cfg=cfg
    )
    twice = _reads_twice(doc, mime, cfg)
    request = _request(doc, cfg)
    async with _page_budget().hold(pages_to_send * (2 if twice else 1)):
        answer = await _render_and_ask(doc, data, mime, request, effective_max, twice=twice)
    elapsed = int((time.perf_counter() - started) * 1000)

    fields: list[FieldValue] = []
    error = TRUNCATED if answer.truncated else None
    if doc.schema_fields:
        parsed, parse_error = ({}, None) if answer.truncated else parse_answer(answer.answer)
        error = error or parse_error
        fields = leaf_values(doc.schema_fields, parsed)
    second_read, unconfirmed = _compare(doc, fields, answer) if error is None else (None, {})
    meta = ExtractionMeta(
        extraction_ms=elapsed,
        fields_extracted=sum(f.extracted for f in fields),
        pages_rendered=answer.pages_rendered,
        pages_sent=answer.pages_sent,
        raw_text=answer.answer[:MAX_TEXT_CHARS] if answer.answer else None,
        markdown_text=answer.markdown,
        error=error,
        second_read=second_read,
        unconfirmed=unconfirmed,
    )
    log.info(
        "document_extracted",
        document_type=doc.document_type,
        ms=elapsed,
        fields=meta.fields_extracted,
        pages=answer.pages_sent,
        error=error,
        second_read=second_read,
        unconfirmed=len(unconfirmed),
    )
    return fields, meta


def _compare(
    doc: DocumentDef, fields: list[FieldValue], answer: _Answer
) -> tuple[SecondRead | None, dict[str, Any]]:
    if answer.check_failed:
        return "failed", {}
    if answer.check is None:
        return None, {}
    checked, check_error = parse_answer(answer.check)
    if check_error:
        return "failed", {}
    unconfirmed = disagreements(fields, leaf_values(doc.schema_fields, checked))
    return ("disagreed" if unconfirmed else "agreed"), unconfirmed
