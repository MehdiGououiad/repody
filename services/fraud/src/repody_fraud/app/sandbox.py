"""Parse an untrusted file in a child process that a hostile file can only kill itself.

The child gets no secrets: it starts from a fork server launched without them, removes any that
remain from its environment, and can't read the worker's memory or environment (the worker is
not dumpable). Its answer is plain data: the parent unpickles it with no class lookup at all, so
a parser exploit in the child can't run code in the worker.

Each document runs in a fresh child with a virtual address-space ceiling (``RLIMIT_AS``), a true
resident-memory watchdog (``/proc/{pid}/statm`` polling on Linux), a CPU-time limit, an IPC
payload cap, and a wall-clock kill. A fresh process per document, rather than a pool:

- ``RLIMIT_CPU`` counts a process's whole life, so a reused child would eventually be killed on
  an innocent file;
- a pool child that dies breaks the whole pool (``BrokenProcessPool``) and fails every document
  in flight, not just the hostile one;
- ``ProcessPoolExecutor`` can't kill one hung child for the wall-clock limit or cancel cleanly.

Only Linux enforces these limits. Elsewhere (a Windows or macOS development machine) the work runs
in the worker's own process, with a warning.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import io
import multiprocessing
import os
import pickle
import re
import sys
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from multiprocessing.connection import Connection, wait
from multiprocessing.process import BaseProcess
from pathlib import Path
from typing import Any, Literal

import structlog

log = structlog.get_logger(__name__)

# The fork server imports these once (pikepdf, pyHanko, PDFium, Pillow); every child inherits them.
_PRELOAD = ["repody_fraud.app.service"]
_JOIN_SECONDS = 5.0
_RSS_POLL_SECONDS = 0.05
_PAGE_SIZE = int(os.sysconf("SC_PAGE_SIZE")) if sys.platform == "linux" else 4096
# Environment variables a parser child must not hold (S3 keys, the Hatchet token, passwords).
_SECRET_ENV = re.compile(r"SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|ACCESS_KEY|PRIVATE", re.I)
_PR_SET_DUMPABLE = 4
_forkserver_lock = threading.Lock()


class _PlainDataUnpickler(pickle.Unpickler):
    """Builds only the built-in types pickle encodes without a class lookup (dict, list, tuple,
    str, bytes, int, float, bool, None). Any class or function reference is refused."""

    def find_class(self, module: str, name: str) -> Any:
        raise pickle.UnpicklingError(f"the sandbox answer refers to {module}.{name}")


def loads_plain(data: bytes) -> Any:
    """Unpickle data from an untrusted child: plain values only."""
    return _PlainDataUnpickler(io.BytesIO(data)).load()


def _secret_env_names() -> list[str]:
    return [name for name in os.environ if _SECRET_ENV.search(name)]


def _drop_secrets_from_env() -> None:
    for name in _secret_env_names():
        os.environ.pop(name, None)


def _protect_worker() -> None:
    """A non-dumpable process's /proc/<pid>/environ and memory are unreadable to its children."""
    if sys.platform == "linux":
        with contextlib.suppress(OSError, AttributeError):
            ctypes.CDLL(None, use_errno=True).prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0)


@dataclass(frozen=True, slots=True)
class SandboxLimits:
    """What one child may use."""

    memory_mb: int = 4096
    cpu_seconds: int = 60
    rss_mb: int = 768
    ipc_max_bytes: int = 16 * 1024 * 1024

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


def _child_rss_bytes(pid: int | None) -> int | None:
    if sys.platform != "linux" or pid is None:
        return None
    try:
        parts = Path(f"/proc/{pid}/statm").read_text(encoding="ascii").split()
        if len(parts) >= 2:
            return int(parts[1]) * _PAGE_SIZE
    except (OSError, ValueError):
        return None
    return None


def _child(conn: Connection, limits: SandboxLimits, target: Callable[[], Any]) -> None:
    # The limits apply after the child has started, so they bound the document, not the imports.
    payload: bytes | None = None
    try:
        _drop_secrets_from_env()
        _apply_limits(limits)
        value = target()
        encoded = pickle.dumps(("ok", value, None), protocol=pickle.HIGHEST_PROTOCOL)
        if len(encoded) > limits.ipc_max_bytes:
            payload = pickle.dumps(("limit", "ipc", None), protocol=pickle.HIGHEST_PROTOCOL)
        else:
            payload = encoded
    except MemoryError:
        payload = pickle.dumps(("limit", "memory", None), protocol=pickle.HIGHEST_PROTOCOL)
    except BaseException as exc:  # anything the parsers raise is reported back
        payload = pickle.dumps(
            ("crash", type(exc).__name__, traceback.format_exc(limit=12)),
            protocol=pickle.HIGHEST_PROTOCOL,
        )
    try:
        try:
            conn.send_bytes(payload)
        except MemoryError:  # the result itself didn't fit in the pipe buffer
            conn.send_bytes(
                pickle.dumps(("limit", "memory", None), protocol=pickle.HIGHEST_PROTOCOL)
            )
    finally:
        conn.close()


@cache
def _context():  # the fork-server context (its type exists only in Linux stubs)
    ctx = multiprocessing.get_context("forkserver")
    ctx.set_forkserver_preload(_PRELOAD)
    _protect_worker()
    return ctx


def _ensure_forkserver() -> None:
    """Start (or restart) the fork server from an environment without secrets."""
    from multiprocessing import forkserver

    with _forkserver_lock:
        saved = {name: os.environ[name] for name in _secret_env_names()}
        try:
            for name in saved:
                del os.environ[name]
            forkserver.ensure_running()
        finally:
            os.environ.update(saved)


def _exit_failure(exitcode: int | None) -> SandboxFailure:
    if sys.platform == "linux":
        import signal

        if exitcode in (-signal.SIGXCPU, -signal.SIGKILL):
            return SandboxFailure("limit", "cpu" if exitcode == -signal.SIGXCPU else "killed")
    return SandboxFailure("crash", f"exit code {exitcode}")


def _run_inline(target: Callable[[], Any], *, limits: SandboxLimits) -> Any:
    _warn_unsandboxed()
    try:
        value = target()
        encoded = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
        if len(encoded) > limits.ipc_max_bytes:
            return SandboxFailure("limit", "ipc")
        return loads_plain(encoded)  # the same contract as the Linux child: plain data only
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


def _wait_for_child(
    process: BaseProcess,
    receiver: Connection,
    cancelled: Connection | None,
    limits: SandboxLimits,
) -> tuple[tuple[str, Any, str | None] | None, SandboxFailure | None, bool]:
    """Wait for child output while enforcing wall clock, RSS cap, and cooperative cancellation."""
    connections = [receiver, cancelled] if cancelled is not None else [receiver]
    rss_limit_bytes = limits.rss_mb * 1024 * 1024
    deadline = time.monotonic() + limits.wall_seconds

    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None, SandboxFailure("limit", "wall clock"), False
        ready = wait(connections, timeout=min(_RSS_POLL_SECONDS, remaining))
        if cancelled is not None and cancelled in ready:
            return None, None, False
        if receiver in ready:
            message: tuple[str, Any, str | None] | None = None
            try:
                message = loads_plain(receiver.recv_bytes(maxlength=limits.ipc_max_bytes + 4096))
            except EOFError:  # the child died before answering
                return None, None, True
            except Exception as exc:  # not plain data: the child is not to be trusted
                log.warning("fraud_sandbox_bad_answer", error=type(exc).__name__)
                return None, SandboxFailure("crash", "invalid answer"), True
            if not (isinstance(message, tuple) and len(message) == 3):
                return None, SandboxFailure("crash", "invalid answer"), True
            return message, None, True
        rss = _child_rss_bytes(process.pid)
        if rss is not None and rss > rss_limit_bytes:
            return None, SandboxFailure("limit", "memory"), False


def run_isolated(
    target: Callable[[], Any],
    *,
    limits: SandboxLimits,
    cancelled: Connection | None = None,
) -> Any:
    """``target()`` in a limited child process, or a ``SandboxFailure``. Blocks: run in a thread.

    ``target`` must pickle (a module-level function, or a ``functools.partial`` of one), and its
    result must be plain data: dicts, lists, tuples, strings, bytes, numbers, booleans and None.
    """
    if sys.platform != "linux":
        return _run_inline(target, limits=limits)
    ctx = _context()
    _ensure_forkserver()
    receiver, sender = ctx.Pipe(duplex=False)
    process = ctx.Process(target=_child, args=(sender, limits, target), daemon=True)
    message: tuple[str, Any, str | None] | None = None
    failure: SandboxFailure | None = None
    wait_for_exit = False
    was_cancelled = False
    try:
        if cancelled is not None and cancelled.poll():
            was_cancelled = True
            return None
        process.start()
        sender.close()  # the child holds the only writer: its death ends the pipe
        message, failure, wait_for_exit = _wait_for_child(process, receiver, cancelled, limits)
        if message is None and failure is None and not wait_for_exit:
            was_cancelled = True
            return None
    finally:
        sender.close()
        receiver.close()
        exitcode = _reap_process(process, wait_for_exit=wait_for_exit)
    if was_cancelled:
        return None
    if failure is not None:
        log.warning(
            "fraud_sandbox_limit_hit",
            detail=failure.detail,
            wall_seconds=limits.wall_seconds,
            rss_mb=limits.rss_mb,
        )
        return failure
    if message is None:
        failure = _exit_failure(exitcode)
        log.warning("fraud_sandbox_child_died", exitcode=exitcode, reason=failure.reason)
        return failure
    status, value, tb = message
    if status == "ok":
        return value
    log.warning("fraud_sandbox_child_failed", status=status, detail=value, child_traceback=tb)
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
