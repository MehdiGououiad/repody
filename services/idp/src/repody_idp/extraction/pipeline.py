"""Extract one document: header inspection -> context check -> page render -> VLM -> fields/Markdown.

Every document is inspected via ``render.inspect()`` before calling the GPU: locked PDFs, invalid
files, and documents exceeding ``AUDIT_INFERENCE_CONTEXT_TOKENS`` fail fast as permanent errors.
"""

import asyncio
import collections
import contextlib
import io
import json
import math
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from functools import cache
from typing import Any, Protocol

import openai
import pypdfium2 as pdfium
import structlog
from pydantic import BaseModel

from repody_common.contracts import ExtractionMeta, SecondRead
from repody_common.document_templates import DocumentDef
from repody_idp.extraction import client, nuextract, render
from repody_idp.extraction.errors import ModelRequestError, PermanentExtractionError
from repody_idp.extraction.fields import FieldValue, disagreements, leaf_values, parse_answer
from repody_idp.settings import get_settings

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


class _PipelineSettings(Protocol):
    @property
    def inference_model(self) -> str: ...
    @property
    def max_output_tokens(self) -> int: ...
    @property
    def second_read(self) -> str: ...
    @property
    def max_pages_per_document(self) -> int | None: ...
    @property
    def inference_context_tokens(self) -> int | None: ...


type ChatFn = Callable[[dict[str, Any]], Awaitable[client.Reply]]


def _reads_twice(doc: DocumentDef, mime: str, *, settings: _PipelineSettings | None = None) -> bool:
    mode = (settings or get_settings()).second_read
    return bool(doc.schema_fields) and (mode == "all" or (mode == "images" and mime != render.PDF))


def _request(doc: DocumentDef, *, settings: _PipelineSettings | None = None) -> dict[str, Any]:
    cfg = settings or get_settings()
    model, max_tokens = cfg.inference_model, cfg.max_output_tokens
    if doc.schema_fields:
        return nuextract.structured_request(doc, model, max_tokens=max_tokens)
    return nuextract.markdown_request(model, max_tokens=max_tokens)


def request_tokens(
    doc: DocumentDef,
    page_pixels: Sequence[int],
    *,
    settings: _PipelineSettings | None = None,
) -> int:
    """Estimate total model context tokens: page images + prompt text + max output tokens."""
    request = _request(doc, settings=settings)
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
    async def hold(self, pages: int) -> AsyncIterator[None]:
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


@cache
def document_slots() -> asyncio.Semaphore:
    """Bound in-flight document loads and extractions in this worker process."""
    return asyncio.Semaphore(max(1, get_settings().worker_concurrency))


def _inspect_and_validate(
    doc: DocumentDef,
    data: bytes,
    *,
    page_limit: int | None,
    settings: _PipelineSettings | None = None,
) -> tuple[str, int, int | None]:
    """Validate source bytes, page limit, and context token budget before invoking the model."""
    cfg = settings or get_settings()
    effective_max: int | None = cfg.max_pages_per_document
    if page_limit is not None:
        effective_max = page_limit if effective_max is None else min(effective_max, page_limit)
    try:
        info = render.inspect(io.BytesIO(data), max_pages=effective_max)
    except render.LockedPdfError as exc:
        raise PermanentExtractionError(str(exc)) from exc
    if info is None or info.pages <= 0:
        raise PermanentExtractionError(
            "The file could not be opened as a supported PDF, PNG, JPEG, or WebP document."
        )
    pages_to_send = info.pages if effective_max is None else min(info.pages, effective_max)
    if cfg.inference_context_tokens is not None:
        estimated = request_tokens(doc, info.page_pixels[:pages_to_send], settings=cfg)
        if estimated > cfg.inference_context_tokens:
            raise PermanentExtractionError(
                f"Document requires ~{estimated} tokens, exceeding the configured "
                f"{cfg.inference_context_tokens}-token model context limit."
            )
    return info.mime, pages_to_send, effective_max


async def _check_read(
    request: dict[str, Any],
    data: bytes,
    mime: str,
    max_pages: int | None,
    *,
    chat_fn: ChatFn | None = None,
) -> client.Reply | None:
    """The second read's reply, or None when it failed (the first read stands, unconfirmed)."""
    ask = chat_fn or client.chat
    parts, _ = await asyncio.to_thread(
        nuextract.page_parts, data, mime, max_pages=max_pages, area=SECOND_READ_AREA
    )
    try:
        return await ask(_with_pages(request, parts))
    except Exception:
        log.warning("second_read_failed", exc_info=True)
        return None


async def _render_and_ask(
    doc: DocumentDef,
    data: bytes,
    mime: str,
    request: dict[str, Any],
    max_pages: int | None,
    *,
    twice: bool = False,
    chat_fn: ChatFn | None = None,
) -> _Answer:
    ask = chat_fn or client.chat
    try:
        parts, total = await asyncio.to_thread(
            nuextract.page_parts, data, mime, max_pages=max_pages
        )
    except (OSError, SyntaxError, pdfium.PdfiumError) as error:
        raise PermanentExtractionError(
            f"The document could not be decoded or rendered: {error}"
        ) from error
    check_task = (
        asyncio.create_task(_check_read(request, data, mime, max_pages, chat_fn=ask))
        if twice
        else None
    )
    try:
        try:
            reply = await ask(_with_pages(request, parts))
        except Exception as error:
            raise ModelRequestError(
                f"The model request failed ({_pages_reached(error, len(parts))} pages sent): {error}",
                pages_sent=_pages_reached(error, len(parts)),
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
    mime: str | None = None,
    *,
    page_limit: int | None = None,
    chat_fn: ChatFn | None = None,
    settings: _PipelineSettings | None = None,
) -> tuple[list[FieldValue], ExtractionMeta]:
    """Inspect, render, and extract one document into leaf values and extraction metadata."""
    _ = mime  # bytes decide via render.inspect()
    started = time.perf_counter()
    detected_mime, pages_to_send, effective_max = await asyncio.to_thread(
        _inspect_and_validate, doc, data, page_limit=page_limit, settings=settings
    )
    twice = _reads_twice(doc, detected_mime, settings=settings)
    request = _request(doc, settings=settings)
    async with _page_budget().hold(pages_to_send * (2 if twice else 1)):
        answer = await _render_and_ask(
            doc,
            data,
            detected_mime,
            request,
            effective_max,
            twice=twice,
            chat_fn=chat_fn,
        )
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
