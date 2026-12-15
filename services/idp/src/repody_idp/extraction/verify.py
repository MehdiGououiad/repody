"""Verify the model's values with a second, independent reading of the document.

Nothing that goes wrong here fails or repeats a paid extraction: values that could not be verified
are reported as ``not_checked``.
"""

import asyncio
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import count
from queue import PriorityQueue
from typing import Any

import structlog

from repody_common.contracts import ValueCheck
from repody_common.document_templates import SchemaField
from repody_idp.extraction import checks, ocr, printed, render, routing, upright
from repody_idp.extraction.source import Source, run_in_pool

log = structlog.get_logger(__name__)

type _Page = Callable[[], list[printed.Line]]

# One page at a time for the whole worker: OCR already uses several threads for one. The document
# with the fewest pages left goes first, so a one-page scan never waits for a long one to end.
_OCR_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="idp-ocr")
# Apart from OCR: the model waits for the direction of the pages.
_UPRIGHT_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="idp-upright")
_waiting: PriorityQueue[tuple[int, int, Future[list[printed.Line]], _Page]] = PriorityQueue()
_arrival = count()


@dataclass(slots=True)
class PrintedText:
    """The text read so far: it grows page by page, and what was read counts if time runs out."""

    lines: list[printed.Line] = field(default_factory=list)
    complete: bool = False  # every page sent to the model was read
    ocr_pages: set[int] = field(default_factory=set)  # (from 1) the pages OCR has read


def _ocr_page(source: Source, page: int) -> list[printed.Line]:
    lines: list[printed.Line] = []
    for image in render.page_images(source.data, source.mime, [page], turns=source.turns):
        with image:
            lines += ocr.read(image, page + 1)
    turn = source.turns.get(page, 0)
    return [replace(line, box=_before_turn(line.box, turn)) for line in lines] if turn else lines


def _before_turn(box: printed.Box | None, degrees: int) -> printed.Box | None:
    """Where ``box`` is on the page as it was uploaded, which is what people look at."""
    if box is None:
        return None
    left, top, right, bottom = box
    match degrees:
        case 90:
            return 1 - bottom, left, 1 - top, right
        case 180:
            return 1 - right, 1 - bottom, 1 - left, 1 - top
        case _:
            return top, 1 - right, bottom, 1 - left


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
        text.ocr_pages.add(page + 1)


@dataclass(frozen=True, slots=True)
class OwnText:
    """What a document says about itself, before any OCR. Pages are from 0."""

    pages: list[int]  # with visible text
    pictures: list[int]
    lines: list[printed.Line]
    texts: dict[int, str]  # the text of ``pages``, without those that also hide some


def own_text(source: Source) -> OwnText:
    """Read the PDF's own text. When that fails, every page is a picture."""
    try:
        return _own_text(source)
    except Exception:
        log.warning("pdf_text_failed", exc_info=True)
        return OwnText([], list(range(source.pages_sent)), [], {})


def _own_text(source: Source) -> OwnText:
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
        return OwnText(with_text, pictures, [], {})
    sizes = render.upright_sizes(source.data, source.pages_sent)
    lines = printed.pdf_lines(source.data, [page + 1 for page in with_text], sizes)
    return OwnText(with_text, pictures, lines, render.visible_texts(source.data, with_text))


async def find_turns(source: Source, own: OwnText, max_pages: int) -> dict[int, int]:
    """The pictures that are not upright. When that fails, they are read as they are."""
    if not own.pictures or len(own.pictures) > max_pages:
        return {}
    try:
        found = await run_in_pool(
            _UPRIGHT_POOL,
            lambda stopped: upright.turns(source.data, source.mime, own.pictures, stopped),
        )
    except Exception:
        log.warning("page_direction_failed", exc_info=True)
        return {}
    if found:
        log.info("pages_turned", pages={page + 1: degrees for page, degrees in found.items()})
    return found


async def read_printed(source: Source, own: OwnText, ocr_max_pages: int, text: PrintedText) -> None:
    """Fill ``text`` from the pages sent to the model: their own text, then what OCR sees on them.

    OCR also reads the pages with their own text: that text can differ from what the page shows, and
    a value missing from it can be inside a picture, or in a font that decodes to other characters.
    """
    text.lines += own.lines
    if len(own.pictures) > ocr_max_pages:
        return
    await _ocr_pages(source, own.pictures, text)
    if len(own.pictures) + len(own.pages) <= ocr_max_pages:
        await _ocr_pages(source, own.pages, text)
    text.complete = True


async def check(
    schema: list[SchemaField],
    fields: dict[str, Any],
    text: PrintedText,
    reading: asyncio.Task[None],
    wait_seconds: float,
) -> dict[str, ValueCheck]:
    """Check the values against whatever printed text could be read in time."""
    try:
        async with asyncio.timeout(wait_seconds):
            await reading
    except TimeoutError:
        log.warning("printed_text_timed_out", wait_seconds=wait_seconds)
    except Exception:
        log.warning("printed_text_failed", exc_info=True)
    return await asyncio.to_thread(
        checks.check_values,
        schema,
        fields,
        text.lines,
        complete=text.complete,
        ocr_pages=text.ocr_pages,
    )
