"""Parse an untrusted file in a child process that a hostile file can only kill itself.

Each document runs in a fresh child with an address-space limit, a CPU-time limit and a
wall-clock kill. A fresh process per document, rather than a pool:

- ``RLIMIT_CPU`` counts a process's whole life, so a reused child would eventually be killed on
  an innocent file;
- a pool child that dies breaks the whole pool (``BrokenProcessPool``) and fails every document
  in flight, not just the hostile one;
- ``ProcessPoolExecutor`` can't kill one hung child for the wall-clock limit.

Documents run one after another within a task, so a worker runs at most ``FRAUD_WORKER_CONCURRENCY``
children at once: memory stays under that many times ``FRAUD_SANDBOX_MEMORY_MB``. The children
fork from a fork server that has imported the parsers once, so a child starts in milliseconds.

Only Linux enforces these limits. Elsewhere (a Windows or macOS development machine) the work runs
in the worker's own process, with a warning.
"""

from __future__ import annotations

import asyncio
import contextlib
import multiprocessing
import sys
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from multiprocessing.connection import Connection, wait
from multiprocessing.process import BaseProcess
from typing import Any, Literal

import structlog

log = structlog.get_logger(__name__)

# The fork server imports these once (pikepdf, pyHanko, PDFium, Pillow); every child inherits them.
_PRELOAD = ["repody_fraud.app.service"]
_JOIN_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class SandboxLimits:
    """What one child may use."""

    memory_mb: int
    cpu_seconds: int

    @property
    def wall_seconds(self) -> float:
        """A child that waits rather than computes is killed after twice its CPU time."""
        return 2.0 * self.cpu_seconds + 5.0


@dataclass(frozen=True, slots=True)
class SandboxFailure:
    """The child did not return: it hit a limit, or it crashed."""

    reason: Literal["limit", "crash"]
    detail: str


def _apply_limits(limits: SandboxLimits) -> None:
    if sys.platform == "linux":
        import resource

        memory = limits.memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        # SIGXCPU at the soft limit; SIGKILL a few seconds later if it is ignored.
        resource.setrlimit(resource.RLIMIT_CPU, (limits.cpu_seconds, limits.cpu_seconds + 5))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))  # a crash never dumps a document to disk


def _child(conn: Connection, limits: SandboxLimits, target: Callable[[], Any]) -> None:
    # The limits apply after the child has started, so they bound the document, not the imports.
    message: tuple[str, Any]
    try:
        _apply_limits(limits)
        message = ("ok", target())
    except MemoryError:
        message = ("limit", "memory")
    except BaseException as exc:  # anything the parsers raise is reported back
        message = ("crash", type(exc).__name__)
    try:
        try:
            conn.send(message)
        except MemoryError:  # the result itself didn't fit: pickling fails before writing
            conn.send(("limit", "memory"))
    finally:
        conn.close()


@cache
def _context():  # the fork-server context (its type exists only in Linux stubs)
    ctx = multiprocessing.get_context("forkserver")
    ctx.set_forkserver_preload(_PRELOAD)
    return ctx


def _exit_failure(exitcode: int | None) -> SandboxFailure:
    if sys.platform == "linux":
        import signal

        if exitcode in (-signal.SIGXCPU, -signal.SIGKILL):
            return SandboxFailure("limit", "cpu" if exitcode == -signal.SIGXCPU else "killed")
    return SandboxFailure("crash", f"exit code {exitcode}")


def _run_inline(target: Callable[[], Any]) -> Any:
    _warn_unsandboxed()
    try:
        return target()
    except MemoryError:
        return SandboxFailure("limit", "memory")
    except Exception as exc:  # the same outcome as a crashed child
        log.exception("fraud_parse_failed")
        return SandboxFailure("crash", type(exc).__name__)


@cache
def _warn_unsandboxed() -> None:
    log.warning(
        "fraud_sandbox_unavailable",
        platform=sys.platform,
        detail="Files are parsed in the worker process without resource limits (Linux only).",
    )


def _reap_process(process: BaseProcess, *, wait_for_exit: bool) -> int | None:
    try:
        if process.pid is None:
            return None
        process.join(_JOIN_SECONDS if wait_for_exit else 0)
        if process.is_alive():
            process.kill()
            process.join()
        return process.exitcode
    finally:
        process.close()


def run_isolated(
    target: Callable[[], Any], *, limits: SandboxLimits, cancelled: Connection | None = None
) -> Any:
    """``target()`` in a limited child process, or a ``SandboxFailure``. Blocks: run in a thread.

    ``target`` and its result must pickle (a module-level function, or a ``functools.partial``
    of one, returning plain data).
    """
    if sys.platform != "linux":
        return _run_inline(target)
    ctx = _context()
    receiver, sender = ctx.Pipe(duplex=False)
    process = ctx.Process(target=_child, args=(sender, limits, target), daemon=True)
    message: tuple[str, Any] | None = None
    failure: SandboxFailure | None = None
    wait_for_exit = False
    try:
        if cancelled is not None and cancelled.poll():
            return None
        process.start()
        sender.close()  # the child holds the only writer: its death ends the pipe

        # Read before joining: a result larger than the pipe buffer blocks the child until read.
        connections = [receiver, cancelled] if cancelled is not None else [receiver]
        ready = wait(connections, timeout=limits.wall_seconds)
        if cancelled is not None and cancelled in ready:
            return None
        if receiver in ready:
            with contextlib.suppress(EOFError):  # EOF: the child died before answering
                message = receiver.recv()
            wait_for_exit = True
        else:
            failure = SandboxFailure("limit", "wall clock")
    finally:
        sender.close()
        receiver.close()
        exitcode = _reap_process(process, wait_for_exit=wait_for_exit)
    if failure is not None:
        log.warning("fraud_sandbox_timeout", wall_seconds=limits.wall_seconds)
        return failure
    if message is None:
        failure = _exit_failure(exitcode)
        log.warning("fraud_sandbox_child_died", exitcode=exitcode, reason=failure.reason)
        return failure
    status, value = message
    if status == "ok":
        return value
    log.warning("fraud_sandbox_child_failed", status=status, detail=value)
    return SandboxFailure("limit" if status == "limit" else "crash", str(value))


async def inspect_isolated(target: Callable[[], Any], *, limits: SandboxLimits) -> Any:
    """Release the Linux sandbox when the calling Hatchet task is cancelled."""
    if sys.platform != "linux":
        return await asyncio.to_thread(run_isolated, target, limits=limits)

    receiver, sender = _context().Pipe(duplex=False)

    def run() -> Any:
        with receiver:
            return run_isolated(target, limits=limits, cancelled=receiver)

    with sender:
        task = asyncio.create_task(asyncio.to_thread(run))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            sender.close()  # EOF wakes the thread, which owns and reaps the parser child.
            with contextlib.suppress(Exception):
                await asyncio.shield(task)
            raise
