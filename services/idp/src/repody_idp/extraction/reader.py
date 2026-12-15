"""Read a document's fields with the model: one request, or several for a long table.

The model gets each page as an image, with the text of the pages that carry their own: on five
digital bank statements that took it from 96.1 % to 99.4 % of rows right. OCR text is never sent: it
did not help on scans, and it must stay an independent check of what the model read. Pages whose
text does not fit the model's context beside their images are sent as images only.

One answer can only hold so many rows. Past ``IDP_PAGES_PER_CALL`` pages, or when an answer is cut
off, each table is read in page ranges, and the other fields in one request over every page.
"""

import asyncio
import json
import math
from collections.abc import Coroutine, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

import openai
import pypdfium2 as pdfium
import structlog

from repody_common.document_templates import DocumentDef, SchemaField
from repody_idp.extraction import client, nuextract
from repody_idp.extraction.errors import ModelRequestError, UnreadableDocumentError
from repody_idp.extraction.fields import parse_answer
from repody_idp.extraction.source import Source, run_in_pool
from repody_idp.settings import IdpWorkerSettings, get_settings

log = structlog.get_logger(__name__)

TRUNCATED = "The model's answer was cut off at its token limit: some values are missing."
TOKEN_PIXELS = 32 * 32
IMAGE_MIN_PIXELS = 1024 * 1024
IMAGE_MAX_PIXELS = 16_777_216
CHARS_PER_TOKEN = 3
# One thread: a cancelled coroutine cannot stop native code that is still working.
RENDER_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="idp-render")
_TRANSIENT_4XX = frozenset({408, 429})


@dataclass(frozen=True, slots=True)
class Answer:
    data: dict[str, Any]
    error: str | None = None  # why the answer is unusable or incomplete

    @property
    def text(self) -> str:
        return json.dumps(self.data, ensure_ascii=False)


def request_tokens(request: dict[str, Any], page_pixels: Sequence[int]) -> int:
    """Estimate total model context tokens: page images + prompt text + max output tokens."""
    images = sum(
        math.ceil(min(max(pixels, IMAGE_MIN_PIXELS), IMAGE_MAX_PIXELS) / TOKEN_PIXELS)
        for pixels in page_pixels
    )
    text = len(json.dumps([request["messages"], request["extra_body"]])) // CHARS_PER_TOKEN
    return images + text + request["max_tokens"]


def _own_text(source: Source, request: dict[str, Any], pages: range) -> str:
    """The text of ``pages`` that carry their own, if it is certain to fit the model's context.

    A token is at least one byte, so the bytes are never too few: digits take one token each.
    """
    text = "\n\n".join(source.texts[page] for page in pages if page in source.texts)
    limit = get_settings().inference_context_tokens
    if not text or limit is None:
        return text
    images = [source.page_pixels[page] for page in pages]
    if request_tokens(request, images) + len(text.encode()) <= limit:
        return text
    log.info("page_text_left_out", pages=len(pages), characters=len(text))
    return ""


async def ask(source: Source, request: dict[str, Any], pages: range) -> client.Reply:
    """Send ``pages`` to the model. Rendered once a request may start, to hold few pages at once."""
    async with client.slot():
        try:
            parts = await run_in_pool(
                RENDER_POOL,
                lambda stopped: nuextract.page_parts(
                    source.data, source.mime, pages=pages, turns=source.turns, stopped=stopped
                ),
            )
        except (OSError, SyntaxError, pdfium.PdfiumError) as error:
            raise UnreadableDocumentError(
                f"The document could not be decoded or rendered: {error}"
            ) from error
        if text := _own_text(source, request, pages):
            parts.append({"type": "text", "text": text})
        message = {"role": "user", "content": parts}
        try:
            return await client.chat({**request, "messages": [*request["messages"][:-1], message]})
        except Exception as error:
            pages_sent = _pages_reached(error, len(pages))
            raise ModelRequestError(
                f"The model request failed ({pages_sent} pages sent): {error}",
                pages_sent=pages_sent,
                non_retryable=_is_non_retryable(error),
            ) from error


async def read_fields(
    doc: DocumentDef, source: Source, cfg: IdpWorkerSettings, *, locale: str | None
) -> Answer:
    """The document's fields, read in as many requests as its tables need."""
    pages = range(source.pages_sent)
    tables = [field for field in doc.schema_fields if field.template_type == "object-array"]
    others = [field for field in doc.schema_fields if field.template_type != "object-array"]

    async def read(fields: list[SchemaField], part: range) -> Answer:
        asked = doc.model_copy(update={"schema_fields": fields})
        request = nuextract.structured_request(
            asked, cfg.inference_model, max_tokens=cfg.max_output_tokens, locale=locale
        )
        reply = await ask(source, request, part)
        data, error = parse_answer(reply.text)
        return Answer(data, TRUNCATED if reply.truncated else error)

    async def read_rows(part: range) -> list[Answer]:
        answer = await read(tables, part)
        if answer.error != TRUNCATED or len(part) == 1:
            return [answer]
        return await in_halves(part)

    async def in_halves(part: range) -> list[Answer]:
        middle = len(part) // 2
        return await _flat(_together([read_rows(part[:middle]), read_rows(part[middle:])]))

    if not tables or len(pages) <= cfg.pages_per_call:
        answer = await read(doc.schema_fields, pages)
        if answer.error != TRUNCATED or not tables or len(pages) == 1:
            return answer
        log.info("answer_cut_off", pages=len(pages))
        rows = in_halves(pages)
    else:
        size = cfg.pages_per_call
        parts = [pages[start : start + size] for start in pages[::size]]
        rows = _flat(_together([read_rows(part) for part in parts]))

    async def read_others() -> list[Answer]:
        return [await read(others, pages)] if others else []

    head, parts_read = await _together([read_others(), rows])
    return _merged(head, parts_read, tables)


def _merged(head: list[Answer], parts: list[Answer], tables: list[SchemaField]) -> Answer:
    """Every row of every part, in page order. Equal rows stay: a document can print two."""
    data = {key: value for answer in head for key, value in answer.data.items()}
    for table in tables:
        found = [answer.data.get(table.name) for answer in parts]
        data[table.name] = [row for rows in found if isinstance(rows, list) for row in rows]
    errors = [answer.error for answer in (*head, *parts) if answer.error]
    return Answer(data, errors[0] if errors else None)


async def _flat[T](lists: Coroutine[Any, Any, list[list[T]]]) -> list[T]:
    return [item for items in await lists for item in items]


async def _together[T](work: list[Coroutine[Any, Any, T]]) -> list[T]:
    """Run ``work`` at the same time; the first failure cancels the rest and is raised as it is."""
    tasks = [asyncio.ensure_future(one) for one in work]
    try:
        return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _pages_reached(error: Exception, pages: int) -> int:
    if isinstance(error, openai.APIStatusError):
        return 0 if error.status_code < 500 else pages
    if isinstance(error, openai.APIConnectionError) and not isinstance(
        error, openai.APITimeoutError
    ):
        return 0
    return pages


def _is_non_retryable(error: Exception) -> bool:
    return (
        isinstance(error, openai.APIStatusError)
        and 400 <= error.status_code < 500
        and error.status_code not in _TRANSIENT_4XX
    )
