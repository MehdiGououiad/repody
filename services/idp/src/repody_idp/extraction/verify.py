"""Verify the model's values with a second, independent reading of the document.

Nothing that goes wrong here fails or repeats a paid extraction: values that could not be verified
are reported as ``not_checked``.
"""

import asyncio
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from threading import Event
from typing import Any

import structlog

from repody_common.contracts import ValueCheck
from repody_common.document_templates import SchemaField
from repody_idp.extraction import checks, ocr, printed, render, routing
from repody_idp.extraction.source import Source, run_in_pool

log = structlog.get_logger(__name__)

# One page at a time for the whole worker: OCR already uses several threads for one.
_OCR_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="idp-ocr")


@dataclass(frozen=True, slots=True)
class PrintedText:
    lines: tuple[printed.Line, ...] = ()
    complete: bool = False  # every page sent to the model was read
    pages_left_to_ocr: tuple[int, ...] = ()  # (from 0) read from the PDF's own text only


def _ocr_pages(source: Source, pages: Sequence[int], stopped: Event) -> list[printed.Line]:
    lines: list[printed.Line] = []
    images = render.page_images(source.data, source.mime, pages, stopped)
    for page, image in zip(pages, images, strict=True):
        with image:
            lines += ocr.read(image, page + 1)
    return lines


def _read(source: Source, ocr_max_pages: int, stopped: Event) -> PrintedText:
    routes = routing.page_routes(source.data, source.mime, source.pages_sent)
    with_text = [route.page for route in routes if route.has_text]
    pictures = [route.page for route in routes if not route.has_text]
    log.info(
        "pages_routed",
        pages_with_text=len(with_text),
        pages_to_ocr=len(pictures),
        reasons=sorted({route.reason for route in routes if route.reason}),
    )
    if len(pictures) > ocr_max_pages:
        return PrintedText()
    lines: list[printed.Line] = []
    if with_text:
        sizes = render.upright_sizes(source.data, source.pages_sent)
        lines += printed.pdf_lines(source.data, [page + 1 for page in with_text], sizes)
    if pictures:
        lines += _ocr_pages(source, pictures, stopped)
    left = with_text if len(routes) <= ocr_max_pages else []
    return PrintedText(tuple(lines), complete=True, pages_left_to_ocr=tuple(left))


async def read_printed(source: Source, ocr_max_pages: int) -> PrintedText:
    """The text of the pages sent to the model: each page's own when it has some, else OCR."""
    return await run_in_pool(_OCR_POOL, partial(_read, source, ocr_max_pages))


async def check(
    schema: list[SchemaField],
    fields: dict[str, Any],
    source: Source,
    reading: asyncio.Task[PrintedText],
    wait_seconds: float,
) -> dict[str, ValueCheck]:
    """Check the values against whatever printed text could be read in time.

    A value missing from a PDF's own text can still be on the page: inside a picture, or in a font
    that decodes to the wrong characters. OCR then reads those pages too before it is called wrong.
    """

    async def against(text: PrintedText) -> dict[str, ValueCheck]:
        return await asyncio.to_thread(
            checks.check_values, schema, fields, text.lines, complete=text.complete
        )

    text = PrintedText()
    confirmed: dict[str, ValueCheck] = {}
    try:
        async with asyncio.timeout(wait_seconds):
            text = await reading
            found = await against(text)
            confirmed = {key: one for key, one in found.items() if one.status == "confirmed"}
            if len(confirmed) == len(found) or not text.pages_left_to_ocr:
                return found
            log.info("values_missing_from_pdf_text", pages_to_ocr=len(text.pages_left_to_ocr))
            more = await run_in_pool(_OCR_POOL, partial(_ocr_pages, source, text.pages_left_to_ocr))
            text = PrintedText((*text.lines, *more), complete=text.complete)
    except TimeoutError:
        log.warning("printed_text_timed_out", wait_seconds=wait_seconds)
    except Exception:
        log.warning("printed_text_failed", exc_info=True)
    return await against(text) | confirmed
