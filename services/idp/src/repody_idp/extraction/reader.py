"""Read some of a document's fields on some of its pages, with one model request.

The model gets each page as an image, with the text of the pages that carry their own: on five
digital bank statements that took it from 96.1 % to 99.4 % of rows right. OCR text is never sent: it
did not help on scans, and it must stay an independent check of what the model read. Pages whose
text does not fit the model's context beside their images are sent as images only.

``plan`` decides the requests; ``merged`` puts their answers together.
"""

import json
import math
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import openai
import pypdfium2 as pdfium
import structlog
from pydantic import Field

from repody_common.document_templates import DocumentDef, DocumentKind
from repody_common.models import ApiModel
from repody_idp.extraction import client, nuextract, render
from repody_idp.extraction.errors import (
    ModelRequestError,
    PermanentExtractionError,
    UnreadableDocumentError,
)
from repody_idp.extraction.fields import parse_answer
from repody_idp.extraction.plan import Call, CallFields, Plan, asked, tables
from repody_idp.extraction.pool import run_in_pool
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


class Answer(ApiModel):
    data: dict[str, Any] = Field(default_factory=dict)
    markdown: str | None = None
    other_kind: DocumentKind | None = None  # what the file is, when its template expects another
    credit_note: bool = False  # its amounts can be printed as negative in other ways
    page: tuple[str, bool] | None = None  # of one page: its invoice, and whether it starts there
    invoice_count: int = 1  # the invoices its pages belong to
    invoice_starts: list[int] = Field(default_factory=list)  # their first pages, when certain
    error: str | None = None  # why the answer is unusable or incomplete

    @property
    def cut_off(self) -> bool:
        return self.error == TRUNCATED

    @property
    def text(self) -> str:
        return self.markdown or json.dumps(self.data, ensure_ascii=False)


def request_tokens(request: dict[str, Any], page_pixels: Sequence[int]) -> int:
    """Estimate total model context tokens: page images + prompt text + max output tokens."""
    images = sum(
        math.ceil(min(max(pixels, IMAGE_MIN_PIXELS), IMAGE_MAX_PIXELS) / TOKEN_PIXELS)
        for pixels in page_pixels
    )
    text = len(json.dumps([request["messages"], request["extra_body"]])) // CHARS_PER_TOKEN
    return images + text + request["max_tokens"]


def request_for(
    doc: DocumentDef, cfg: IdpWorkerSettings, *, locale: str | None = None
) -> dict[str, Any]:
    """The request without its pages."""
    model, max_tokens = cfg.inference_model, cfg.max_output_tokens
    if doc.schema_fields:
        return nuextract.structured_request(doc, model, max_tokens=max_tokens, locale=locale)
    return nuextract.markdown_request(model, max_tokens=max_tokens)


def asking(doc: DocumentDef, fields: CallFields = "all") -> DocumentDef:
    """``doc`` with the question about the file itself, asked once."""
    return doc if fields == "tables" else nuextract.asking_kind(doc)


async def read(
    doc: DocumentDef, data: bytes, plan: Plan, call: Call, *, locale: str | None = None
) -> Answer:
    """One request's answer."""
    if call.fields == "page":
        return await _read_page(nuextract.asking_page(doc), data, plan, call)
    part = doc.model_copy(update={"schema_fields": asked(doc, call)})
    wanted = asking(part, call.fields)
    request = request_for(wanted, get_settings(), locale=locale)
    reply = await _ask(data, plan, request, call.pages, with_text=bool(doc.schema_fields))
    if not doc.schema_fields:
        if not reply.text:
            raise PermanentExtractionError("The model returned no Markdown for the document.")
        return Answer(markdown=reply.text, error=TRUNCATED if reply.truncated else None)
    found, error = parse_answer(reply.text)
    kind = None if wanted is part else found.pop(nuextract.KIND, None)
    return Answer(
        data=found,
        other_kind=nuextract.other_kind(doc, kind),
        credit_note=nuextract.is_credit_note(kind),
        error=TRUNCATED if reply.truncated else error,
    )


async def _read_page(question: DocumentDef, data: bytes, plan: Plan, call: Call) -> Answer:
    request = request_for(question, get_settings())
    reply = await _ask(data, plan, request, call.pages, with_text=True)
    found, error = parse_answer(reply.text)
    return Answer(page=nuextract.page_invoice(found), error=TRUNCATED if reply.truncated else error)


def merged(doc: DocumentDef, answers: Sequence[tuple[Call, Answer]]) -> Answer:
    """Every row of every part, in page order. Equal rows stay: a document can print two."""
    ordered = [answer for _, answer in sorted(answers, key=lambda one: one[0].start)]
    pages = [one.page for one in ordered if one.page]
    about = {
        "invoice_count": nuextract.count_invoices(pages),
        "invoice_starts": nuextract.invoice_starts(pages),
        "error": next((one.error for one in ordered if one.error), None),
    }
    whole = [answer for call, answer in answers if call.fields == "all"]
    if whole:
        return whole[0].model_copy(update=about)
    data: dict[str, Any] = {}
    for call, answer in answers:
        if call.fields == "others":
            data |= answer.data
    for table in tables(doc):
        found = [answer.data.get(table.name) for answer in ordered]
        data[table.name] = [row for rows in found if isinstance(rows, list) for row in rows]
    return Answer(
        data=data,
        other_kind=next((one.other_kind for one in ordered if one.other_kind), None),
        credit_note=any(one.credit_note for one in ordered),
        **about,
    )


async def _ask(
    data: bytes, plan: Plan, request: dict[str, Any], pages: range, *, with_text: bool
) -> client.Reply:
    """Send ``pages`` to the model. Rendered once a request may start, to hold few pages at once."""
    async with client.slot():
        try:
            parts = await run_in_pool(
                RENDER_POOL,
                lambda stopped: nuextract.page_parts(
                    data, plan.mime, pages=pages, turns=plan.turns, stopped=stopped
                ),
            )
        except (OSError, SyntaxError, pdfium.PdfiumError) as error:
            raise UnreadableDocumentError(
                f"The document could not be decoded or rendered: {error}"
            ) from error
        if with_text and (text := await _own_text(data, plan, request, pages)):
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


async def _own_text(data: bytes, plan: Plan, request: dict[str, Any], pages: range) -> str:
    """The text of ``pages`` that carry their own, if it is certain to fit the model's context.

    A token is at least one byte, so the bytes are never too few: digits take one token each.
    """
    carrying = [page for page in pages if page in set(plan.text_pages)]
    if not carrying:
        return ""
    try:
        texts = await run_in_pool(RENDER_POOL, lambda _: render.visible_texts(data, carrying))
    except Exception:
        log.warning("pdf_text_failed", exc_info=True)
        return ""
    text = "\n\n".join(texts[page] for page in carrying if page in texts)
    if not text:
        return ""
    wrapped = f"<document_text>\n{text}\n</document_text>"
    limit = get_settings().inference_context_tokens
    if limit is None:
        return wrapped
    images = [plan.page_pixels[page] for page in pages]
    if request_tokens(request, images) + len(wrapped.encode()) <= limit:
        return wrapped
    log.info("page_text_left_out", pages=len(pages), characters=len(wrapped))
    return ""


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
