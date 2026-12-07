"""Extract one document: page images -> the model -> one value per field, or Markdown.

Everything goes to NuExtract3, all pages in one request: documents with fields in structured
mode, documents without fields in its Markdown mode.

A document with fields is read twice (AUDIT_SECOND_READ), at once: as the model gets it
(``render.model_size``) and at half those pixels. The model's misreads depend on the size of the
page it sees and repeat at that size, so two reads at different sizes rarely make the same one: a
field they disagree on is reported as unconfirmed (flagged, the run needs review) instead of
passing on a value the model may have misread.
"""

import asyncio
import io
import time
from collections.abc import Sequence
from functools import cache
from typing import Any

import structlog
from pydantic import BaseModel
from repody_idp.extraction.pipeline import (
    CHARS_PER_TOKEN as CHARS_PER_TOKEN,
)
from repody_idp.extraction.pipeline import (
    IMAGE_MAX_PIXELS as IMAGE_MAX_PIXELS,
)
from repody_idp.extraction.pipeline import (
    IMAGE_MIN_PIXELS as IMAGE_MIN_PIXELS,
)
from repody_idp.extraction.pipeline import (
    MAX_TEXT_CHARS as MAX_TEXT_CHARS,
)
from repody_idp.extraction.pipeline import (
    PAGES_IN_FLIGHT as PAGES_IN_FLIGHT,
)
from repody_idp.extraction.pipeline import (
    SECOND_READ_AREA as SECOND_READ_AREA,
)
from repody_idp.extraction.pipeline import (
    TOKEN_PIXELS as TOKEN_PIXELS,
)
from repody_idp.extraction.pipeline import (
    TRUNCATED as TRUNCATED,
)
from repody_idp.extraction.pipeline import (
    _PageBudget as _PageBudget,
)
from repody_idp.extraction.pipeline import (
    _pages_reached as _pages_reached,
)
from repody_idp.extraction.pipeline import (
    _with_pages as _with_pages,
)
from repody_idp.extraction.pipeline import (
    request_tokens as _idp_request_tokens,
)

from repody.extraction import client, nuextract, render
from repody.extraction.fields import FieldValue, disagreements, leaf_values, parse_answer
from repody.schemas.run import ExtractionMeta, SecondRead
from repody.schemas.workflow import DocumentDef
from repody.settings import get_settings

log = structlog.get_logger(__name__)


class ModelRequestError(Exception):
    """The model request failed; ``pages_sent`` is how many of its pages reached the server."""

    def __init__(self, pages_sent: int) -> None:
        super().__init__(f"The model request failed ({pages_sent} pages sent).")
        self.pages_sent = pages_sent


class _Answer(BaseModel):
    answer: str | None = None
    markdown: str | None = None
    truncated: bool = False
    pages_rendered: int = 0
    pages_sent: int = 0
    check: str | None = None
    check_failed: bool = False


def _reads_twice(doc: DocumentDef, mime: str) -> bool:
    mode = get_settings().second_read
    return bool(doc.schema_fields) and (mode == "all" or (mode == "images" and mime != render.PDF))


def _request(doc: DocumentDef) -> dict[str, Any]:
    settings = get_settings()
    model, max_tokens = settings.inference_model, settings.max_output_tokens
    if doc.schema_fields:
        return nuextract.structured_request(doc, model, max_tokens=max_tokens)
    return nuextract.markdown_request(model, max_tokens=max_tokens)


def request_tokens(doc: DocumentDef, page_pixels: Sequence[int]) -> int:
    return _idp_request_tokens(doc, page_pixels)  # pyright: ignore[reportArgumentType]


@cache
def _page_budget() -> _PageBudget:
    return _PageBudget(PAGES_IN_FLIGHT)


def _pages_to_send(data: bytes, mime: str, max_pages: int | None) -> int:
    if mime != render.PDF:
        return 1
    info = render.inspect(io.BytesIO(data))
    pages = info.pages if info else 1
    return min(pages, max_pages or pages)


async def _ask_model(doc: DocumentDef, data: bytes, mime: str, request: dict[str, Any]) -> _Answer:
    max_pages = get_settings().max_pages_per_document
    pages = await asyncio.to_thread(_pages_to_send, data, mime, max_pages)
    twice = _reads_twice(doc, mime)
    async with _page_budget().hold(pages * (2 if twice else 1)):
        return await _render_and_ask(doc, data, mime, request, max_pages, twice=twice)


async def _check_read(
    request: dict[str, Any], data: bytes, mime: str, max_pages: int | None
) -> client.Reply | None:
    """The second read's reply, or None when it failed (the first read stands, unconfirmed)."""
    parts, _ = await asyncio.to_thread(
        nuextract.page_parts, data, mime, max_pages=max_pages, area=SECOND_READ_AREA
    )
    try:
        return await client.chat(_with_pages(request, parts))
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
) -> _Answer:
    parts, total = await asyncio.to_thread(nuextract.page_parts, data, mime, max_pages=max_pages)
    check_task = asyncio.create_task(_check_read(request, data, mime, max_pages)) if twice else None
    try:
        reply = await client.chat(_with_pages(request, parts))
    except Exception as error:
        if check_task:
            check_task.cancel()
        raise ModelRequestError(_pages_reached(error, len(parts))) from error
    except BaseException:  # cancelled (the run's time limit): the check read goes too
        if check_task:
            check_task.cancel()
        raise
    pages = {"pages_rendered": total, "pages_sent": len(parts), "truncated": reply.truncated}
    if doc.schema_fields:
        check = await check_task if check_task else None
        usable = check is not None and not check.truncated
        return _Answer(
            answer=reply.text,
            check=check.text if check is not None and usable else None,
            check_failed=twice and not usable,
            **pages,
        )
    if not reply.text:
        raise RuntimeError("The model returned no Markdown for the document.")
    return _Answer(markdown=reply.text[:MAX_TEXT_CHARS], **pages)


async def extract(
    doc: DocumentDef, data: bytes, mime: str
) -> tuple[list[FieldValue], ExtractionMeta]:
    started = time.perf_counter()
    answer = await _ask_model(doc, data, mime, _request(doc))
    elapsed = int((time.perf_counter() - started) * 1000)

    fields: list[FieldValue] = []
    error = TRUNCATED if answer.truncated else None
    if doc.schema_fields:
        # A cut-off answer can still parse as JSON (json-repair closes it), so it is not read.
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
    """``(second_read, unconfirmed)`` for ExtractionMeta: what the second read says of the first."""
    if answer.check_failed:
        return "failed", {}
    if answer.check is None:
        return None, {}  # no second read
    checked, check_error = parse_answer(answer.check)
    if check_error:
        return "failed", {}
    unconfirmed = disagreements(fields, leaf_values(doc.schema_fields, checked))
    return ("disagreed" if unconfirmed else "agreed"), unconfirmed
