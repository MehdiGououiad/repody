"""How blocking work on a document's pages runs off the event loop."""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial
from threading import Event


async def run_in_pool[T](pool: ThreadPoolExecutor, work: Callable[[Event], T]) -> T:
    """Run ``work`` in ``pool``; cancelling the caller tells it to stop after its current page."""
    stopped = Event()
    try:
        return await asyncio.get_running_loop().run_in_executor(
            pool, partial(copy_context().run, partial(work, stopped))
        )
    finally:
        stopped.set()
