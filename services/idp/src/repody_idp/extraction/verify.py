"""Verify the model's values with a second, independent reading of the document.

Nothing that goes wrong here fails or repeats a paid extraction: values that could not be verified
are reported as ``not_checked``.
"""

import asyncio
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from functools import partial
from itertools import count
from queue import PriorityQueue
from typing import Any

import structlog
from pydantic import Field

from repody_common.contracts import ValueCheck
from repody_common.document_templates import SchemaField, is_empty
from repody_common.models import ApiModel
from repody_idp.extraction import checks, ocr, printed, render, upright
from repody_idp.extraction.fields import leaves
from repody_idp.extraction.plan import Plan
from repody_idp.extraction.pool import run_in_pool
from repody_idp.settings import get_settings

log = structlog.get_logger(__name__)

type _Page = Callable[[], list[printed.Line]]

# The whole worker's OCR, one thread for each page: reading three pages at once takes 40 % less CPU
# time than giving three threads to one. The document with the fewest pages left goes first, so a
# one-page scan never waits for a long one to end.
_OCR_POOL = ThreadPoolExecutor(get_settings().ocr_threads, thread_name_prefix="idp-ocr")
# Apart from OCR: the model waits for the direction of the pages.
_UPRIGHT_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="idp-upright")
_waiting: PriorityQueue[tuple[int, int, Future[list[printed.Line]], _Page]] = PriorityQueue()
_arrival = count()


class PrintedText(ApiModel):
    """The text read so far: it grows page by page, and what was read counts if time runs out."""

    lines: list[printed.Line] = Field(default_factory=list)
    complete: bool = False  # every page sent to the model was read
    ocr_pages: set[int] = Field(default_factory=set)  # (from 1) the pages OCR has read


def _ocr_page(data: bytes, plan: Plan, page: int) -> list[printed.Line]:
    lines: list[printed.Line] = []
    for image in render.page_images(data, plan.mime, [page], turns=plan.turns):
        with image:
            lines += ocr.read(image, page + 1)
    turn = plan.turns.get(page, 0)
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


async def _ocr_pages(data: bytes, plan: Plan, pages: Sequence[int], text: PrintedText) -> None:
    """Add ``pages`` to ``text``; cancelling stops after the pages being read.

    No more of them wait than can be read at once, so that the pages left decide who goes next.
    """
    to_read = iter(enumerate(pages))

    async def read_next() -> None:
        for done, page in to_read:
            result: Future[list[printed.Line]] = Future()
            read = partial(_ocr_page, data, plan, page)
            _waiting.put((len(pages) - done, next(_arrival), result, read))
            _OCR_POOL.submit(_run_next_page)
            text.lines += await asyncio.wrap_future(result)
            text.ocr_pages.add(page + 1)

    async with asyncio.TaskGroup() as readers:
        for _ in range(get_settings().ocr_threads):
            readers.create_task(read_next())


async def find_turns(
    data: bytes, mime: str, pictures: Sequence[int], max_pages: int
) -> dict[int, int]:
    """The pictures that are not upright. When that fails, they are read as they are."""
    if not pictures or len(pictures) > max_pages:
        return {}
    try:
        found = await run_in_pool(
            _UPRIGHT_POOL, lambda stopped: upright.turns(data, mime, pictures, stopped)
        )
    except Exception:
        log.warning("page_direction_failed", exc_info=True)
        return {}
    if found:
        log.info("pages_turned", pages={page + 1: degrees for page, degrees in found.items()})
    return found


async def read_printed(data: bytes, plan: Plan) -> PrintedText:
    """What the pages sent to the model say: their own text, then what OCR sees on them.

    OCR also reads the pages with their own text: that text can differ from what the page shows, and
    a value missing from it can be inside a picture, or in a font that decodes to other characters.
    """
    text, cfg = PrintedText(), get_settings()
    try:
        async with asyncio.timeout(cfg.ocr_timeout_seconds):
            await _read_printed(data, plan, cfg.ocr_max_pages, text)
    except TimeoutError:
        log.warning("printed_text_timed_out", seconds=cfg.ocr_timeout_seconds)
    except Exception:
        log.warning("printed_text_failed", exc_info=True)
    return text


async def _read_printed(data: bytes, plan: Plan, max_pages: int, text: PrintedText) -> None:
    own, pictures = plan.text_pages, plan.pictures
    try:
        text.lines += await asyncio.to_thread(_own_lines, data, plan)
    except Exception:
        log.warning("pdf_text_failed", exc_info=True)
        own, pictures = [], list(range(plan.pages_sent))
    if len(pictures) > max_pages:
        return
    await _ocr_pages(data, plan, pictures, text)
    if len(pictures) + len(own) <= max_pages:
        await _ocr_pages(data, plan, own, text)
    text.complete = True


def _own_lines(data: bytes, plan: Plan) -> list[printed.Line]:
    if not plan.text_pages:
        return []
    sizes = render.upright_sizes(data, plan.pages_sent)
    return printed.pdf_lines(data, [page + 1 for page in plan.text_pages], sizes)


def check(
    schema: list[SchemaField],
    fields: dict[str, Any],
    text: PrintedText,
    *,
    credit_note: bool = False,
) -> dict[str, ValueCheck]:
    """Check the values against whatever printed text could be read in time."""
    required = {
        key: ValueCheck(status="not_checked", reason="required")
        for key, field, _ in leaves(schema)
        if field.required and is_empty(fields.get(key))
    }
    # A check that found the value on the page says more.
    return required | checks.check_values(
        schema,
        fields,
        text.lines,
        complete=text.complete,
        ocr_pages=text.ocr_pages,
        credit_note=credit_note,
    )
