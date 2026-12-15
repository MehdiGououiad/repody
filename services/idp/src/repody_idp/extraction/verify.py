"""Verify the model's values with a second, independent reading of the document.

Nothing that goes wrong here fails or repeats a paid extraction: values that could not be verified
are reported as ``not_checked``.
"""

import asyncio
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from itertools import count
from queue import PriorityQueue
from typing import Any

import structlog

from repody_common.contracts import ValueCheck
from repody_common.document_templates import SchemaField
from repody_idp.extraction import checks, ocr, printed, render, routing
from repody_idp.extraction.source import Source

log = structlog.get_logger(__name__)

type _Page = Callable[[], list[printed.Line]]

# One page at a time for the whole worker: OCR already uses several threads for one. The document
# with the fewest pages left goes first, so a one-page scan never waits for a long one to end.
_OCR_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="idp-ocr")
_waiting: PriorityQueue[tuple[int, int, Future[list[printed.Line]], _Page]] = PriorityQueue()
_arrival = count()


@dataclass(slots=True)
class PrintedText:
    """The text read so far: it grows page by page, and what was read counts if time runs out."""

    lines: list[printed.Line] = field(default_factory=list)
    complete: bool = False  # every page sent to the model was read
    pages_left_to_ocr: tuple[int, ...] = ()  # (from 0) read from the PDF's own text only


def _ocr_page(source: Source, page: int) -> list[printed.Line]:
    lines: list[printed.Line] = []
    for image in render.page_images(source.data, source.mime, [page]):
        with image:
            lines += ocr.read(image, page + 1)
    return lines


def _run_next_page() -> None:
    _, _, result, read = _waiting.get_nowait()
    if not result.set_running_or_notify_cancel():
        return
    try:
        result.set_result(read())
    except BaseException as error:  # noqa: BLE001 - handed to the document waiting for this page
        result.set_exception(error)


async def _ocr_pages(source: Source, pages: Sequence[int], text: PrintedText) -> None:
    """Add ``pages`` to ``text`` one by one; cancelling stops after the page being read."""
    for done, page in enumerate(pages):
        result: Future[list[printed.Line]] = Future()
        _waiting.put((len(pages) - done, next(_arrival), result, partial(_ocr_page, source, page)))
        _OCR_POOL.submit(_run_next_page)
        text.lines += await asyncio.wrap_future(result)


def _own_text(source: Source) -> tuple[list[int], list[int], list[printed.Line]]:
    """The pages with visible text, the pages that are only a picture, and the text of the first."""
    routes = routing.page_routes(source.data, source.mime, source.pages_sent)
    with_text = [route.page for route in routes if route.has_text]
    pictures = [route.page for route in routes if not route.has_text]
    log.info(
        "pages_routed",
        pages_with_text=len(with_text),
        pages_to_ocr=len(pictures),
        reasons=sorted({route.reason for route in routes if route.reason}),
    )
    if not with_text:
        return with_text, pictures, []
    sizes = render.upright_sizes(source.data, source.pages_sent)
    lines = printed.pdf_lines(source.data, [page + 1 for page in with_text], sizes)
    return with_text, pictures, lines


async def read_printed(source: Source, ocr_max_pages: int, text: PrintedText) -> None:
    """Fill ``text`` from the pages sent to the model: each page's own when it has some, else OCR."""
    with_text, pictures, lines = await asyncio.to_thread(_own_text, source)
    text.lines += lines
    if len(pictures) > ocr_max_pages:
        return
    await _ocr_pages(source, pictures, text)
    if len(with_text) + len(pictures) <= ocr_max_pages:
        text.pages_left_to_ocr = tuple(with_text)
    text.complete = True


async def check(
    schema: list[SchemaField],
    fields: dict[str, Any],
    source: Source,
    text: PrintedText,
    reading: asyncio.Task[None],
    wait_seconds: float,
) -> dict[str, ValueCheck]:
    """Check the values against whatever printed text could be read in time.

    A value missing from a PDF's own text can still be on the page: inside a picture, or in a font
    that decodes to the wrong characters. OCR then reads those pages too before it is called wrong.
    """

    async def against_text() -> dict[str, ValueCheck]:
        return await asyncio.to_thread(
            checks.check_values, schema, fields, text.lines, complete=text.complete
        )

    confirmed: dict[str, ValueCheck] = {}
    try:
        async with asyncio.timeout(wait_seconds):
            await reading
            found = await against_text()
            confirmed = {key: one for key, one in found.items() if one.status == "confirmed"}
            if len(confirmed) == len(found) or not text.pages_left_to_ocr:
                return found
            log.info("values_missing_from_pdf_text", pages_to_ocr=len(text.pages_left_to_ocr))
            text.complete = False
            await _ocr_pages(source, text.pages_left_to_ocr, text)
            text.complete = True
    except TimeoutError:
        log.warning("printed_text_timed_out", wait_seconds=wait_seconds)
    except Exception:
        log.warning("printed_text_failed", exc_info=True)
    return await against_text() | confirmed
