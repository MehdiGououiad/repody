"""An inspected document, and how blocking work on its pages runs off the event loop."""

import asyncio
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass, field
from functools import partial
from threading import Event


@dataclass(frozen=True, slots=True)
class Source:
    """An inspected document: its bytes, what they are, and the pages the model will read."""

    data: bytes
    mime: str
    pages: int
    pages_sent: int
    page_pixels: tuple[int, ...]  # of each page sent, as the model gets it
    # (from 0) the own text of each page that has some, all of it visible
    texts: Mapping[int, str] = field(default_factory=dict)
    # (from 0) the degrees, counter-clockwise, that put a page upright; the others are
    turns: Mapping[int, int] = field(default_factory=dict)


async def run_in_pool[T](pool: ThreadPoolExecutor, work: Callable[[Event], T]) -> T:
    """Run ``work`` in ``pool``; cancelling the caller tells it to stop after its current page."""
    stopped = Event()
    try:
        return await asyncio.get_running_loop().run_in_executor(
            pool, partial(copy_context().run, partial(work, stopped))
        )
    finally:
        stopped.set()
