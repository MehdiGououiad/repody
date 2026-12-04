"""The sandbox: a file that exhausts memory or CPU, or crashes the reader, goes to review and the
worker carries on. The limits are enforced on Linux only (the platform the worker runs on)."""

import asyncio
import io
import os
import sys
import time
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path

import pytest
from conftest import InMemoryStorage, source, text_pdf
from PIL import Image

from repody_common.contracts import CaseRef, FraudScanInput
from repody_fraud.app import service as service_module
from repody_fraud.app.sandbox import SandboxFailure, SandboxLimits, inspect_isolated, run_isolated
from repody_fraud.app.service import FraudService
from repody_fraud.settings import get_settings

linux_only = pytest.mark.skipif(sys.platform != "linux", reason="rlimits are enforced on Linux")
_TINY = SandboxLimits(memory_mb=512, cpu_seconds=1)


# Test-only workloads. Module-level, so the child process can import them.


def _answer(value: int) -> int:
    return value * 2


def _fail(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("the reader broke")


def _eat_memory(*_args: object, **_kwargs: object) -> int:
    return len(bytearray(2 * 1024 * 1024 * 1024))


def _burn_cpu(*_args: object, **_kwargs: object) -> int:
    n = 0
    while True:
        n += 1


def _hang(*_args: object, **_kwargs: object) -> None:
    time.sleep(60)


def _abort(*_args: object, **_kwargs: object) -> None:
    os.abort()


def _record_pid_and_wait(path: Path) -> None:
    path.write_text(str(os.getpid()))
    _hang()


def _wait_for_pid(path: Path) -> int:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if path.exists() and (pid := path.read_text()):
            return int(pid)
        time.sleep(0.025)
    raise TimeoutError("The parser did not start")


@pytest.fixture
def tight_limits(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("FRAUD_SANDBOX_MEMORY_MB", str(_TINY.memory_mb))
    monkeypatch.setenv("FRAUD_SANDBOX_CPU_SECONDS", str(_TINY.cpu_seconds))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_a_result_comes_back() -> None:
    assert run_isolated(partial(_answer, 21), limits=_TINY) == 42


def test_a_crash_is_a_failure_not_an_exception() -> None:
    assert run_isolated(_fail, limits=_TINY) == SandboxFailure("crash", "RuntimeError")


@linux_only
@pytest.mark.parametrize(
    ("workload", "detail"),
    [(_eat_memory, "memory"), (_burn_cpu, "cpu"), (_hang, "wall clock")],
    ids=["memory", "cpu", "wall-clock"],
)
def test_a_child_over_a_limit_is_stopped(workload: Callable[..., object], detail: str) -> None:
    started = time.monotonic()
    assert run_isolated(workload, limits=_TINY) == SandboxFailure("limit", detail)
    assert time.monotonic() - started < _TINY.wall_seconds + 5


@linux_only
def test_a_child_killed_by_a_signal_is_a_crash() -> None:
    failure = run_isolated(_abort, limits=_TINY)
    assert isinstance(failure, SandboxFailure)
    assert failure.reason == "crash"


@linux_only
async def test_cancellation_reaps_a_running_parser(tmp_path: Path) -> None:
    pid_file = tmp_path / "parser-pid"
    limits = SandboxLimits(memory_mb=512, cpu_seconds=30)
    task = asyncio.create_task(
        inspect_isolated(partial(_record_pid_and_wait, pid_file), limits=limits)
    )
    try:
        pid = await asyncio.to_thread(_wait_for_pid, pid_file)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5)
    assert not await asyncio.to_thread(Path(f"/proc/{pid}").exists)


@linux_only
@pytest.mark.parametrize("workload", [_eat_memory, _burn_cpu], ids=["memory", "cpu"])
async def test_a_file_over_a_limit_goes_to_review_and_the_worker_carries_on(
    workload: Callable[..., object],
    tight_limits: None,
    storage: InMemoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hostile = text_pdf(b"BT /F1 12 Tf 72 720 Td (HOSTILE) Tj ET")
    ref = source(hostile, artifact_id="art-hostile")
    storage.objects[ref.storage_key] = hostile
    service = FraudService(storage=storage)
    with monkeypatch.context() as patch:
        patch.setattr(service_module, "inspect_file", workload)
        out = await service.run_scan(
            FraudScanInput(case=CaseRef(case_id="c1", account_id="a1", artifacts=[ref]))
        )
    assert [(f.code, f.source_artifact_id) for f in out.findings] == [
        ("FILE_LIMIT_EXCEEDED", "art-hostile")
    ]
    assert out.requires_four_eyes is True

    genuine = text_pdf()
    ref = source(genuine)
    storage.objects[ref.storage_key] = genuine
    again = await service.run_scan(
        FraudScanInput(case=CaseRef(case_id="c2", account_id="a1", artifacts=[ref]))
    )
    assert (again.findings, again.requires_four_eyes) == ([], False)


async def test_a_large_preview_comes_back_from_the_child(
    service: FraudService, storage: InMemoryStorage
) -> None:
    noise = Image.frombytes("RGB", (1200, 1200), os.urandom(1200 * 1200 * 3))
    out_png = io.BytesIO()
    noise.save(out_png, format="PNG")  # a few MB: far more than a pipe's buffer
    data = out_png.getvalue()
    ref = source(data, mime="image/png")
    storage.objects[ref.storage_key] = data
    out = await service.run_scan(
        FraudScanInput(case=CaseRef(case_id="c1", account_id="a1", artifacts=[ref]))
    )
    assert out.generated_artifacts[0].byte_size > 1_000_000
