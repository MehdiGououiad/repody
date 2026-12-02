"""Self-contained in-memory launcher for modular E2E tests (ADR 014).

Runs the real ``repody-core`` FastAPI application over uvicorn backed by in-memory stores,
shared artifact storage, an ephemeral Ed25519 license, and an in-process
``PipelineOrchestrator`` invoking ``FraudService`` directly so full-stack Playwright tests
run cleanly in CI and on developer laptops with zero external Postgres, S3, Hatchet, or GPU
dependencies.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import os
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from repody_common.contracts import (
    FourEyesApprovalEvent,
    FraudPostVerifyInput,
    FraudPostVerifyOutput,
    FraudPreCheckInput,
    FraudPreCheckOutput,
    FraudScanInput,
    FraudScanOutput,
    IdpStageInput,
    IdpStageOutput,
)
from repody_common.entitlements import LicenseClaims, ModuleId, sign_license_token
from repody_common.ids import new_id

_ROOT = Path(__file__).resolve().parents[2]


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class _NoopEngine:
    async def dispose(self) -> None:
        await asyncio.sleep(0)


class _SharedArtifactStorage:
    """In-memory object storage shared by Core (``CaseArtifactStorage``) and Fraud."""

    def __init__(self) -> None:
        self._blobs: dict[str, bytes] = {}

    async def put(self, key: str, data: bytes, mime_type: str) -> str:
        del mime_type
        self._blobs[key] = data
        return "e2e-bucket"

    async def get(
        self,
        key: str,
        *,
        bucket: str | None = None,
        max_bytes: int | None = None,
    ) -> bytes:
        del bucket
        if key not in self._blobs:
            raise FileNotFoundError(key)
        raw = self._blobs[key]
        if max_bytes is not None and len(raw) > max_bytes:
            raise ValueError(f"Artifact {key} exceeds max_bytes={max_bytes}")
        return raw

    async def delete(self, key: str) -> None:
        self._blobs.pop(key, None)

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        await self.put(key, data, content_type)

    async def get_bytes(
        self,
        key: str,
        *,
        bucket: str | None = None,
        max_bytes: int | None = None,
    ) -> bytes:
        return await self.get(key, bucket=bucket, max_bytes=max_bytes)


class _LocalStageInvoker:
    """In-process ``StageInvoker`` calling ``FraudService`` directly."""

    def __init__(self, fraud_service: Any) -> None:
        self._fraud = fraud_service

    async def run_idp(self, payload: IdpStageInput) -> IdpStageOutput:
        raise RuntimeError(f"IDP stage is unavailable in zero-GPU E2E ({payload.workflow_id}).")

    async def run_fraud_pre_check(self, payload: FraudPreCheckInput) -> FraudPreCheckOutput:
        return await self._fraud.run_pre_check(payload)

    async def run_fraud_post_verify(self, payload: FraudPostVerifyInput) -> FraudPostVerifyOutput:
        return await self._fraud.run_post_verify(payload)

    async def run_fraud_scan(self, payload: FraudScanInput) -> FraudScanOutput:
        return await self._fraud.run_scan(payload)


class _InProcessPipelineDispatcher:
    """Executes Core pipelines on the running asyncio loop with Four-Eyes wait support."""

    def __init__(self, orchestrator: Any) -> None:
        self._orchestrator = orchestrator
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._approval_waiters: dict[str, asyncio.Future[FourEyesApprovalEvent]] = {}

    async def publish_approval_decision(self, event: FourEyesApprovalEvent) -> None:
        fut = self._approval_waiters.pop(event.approval_id, None)
        if fut is not None and not fut.done():
            fut.set_result(event)

    async def _wait_for_decision(self, approval_id: str) -> FourEyesApprovalEvent:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[FourEyesApprovalEvent] = loop.create_future()
        self._approval_waiters[approval_id] = fut
        return await fut

    async def dispatch_pipeline(self, task_input: Any) -> str | None:
        run_id = new_id("local")
        task = asyncio.create_task(
            self._orchestrator.execute_pipeline(
                task_input,
                wait_for_decision=self._wait_for_decision,
            )
        )
        self._tasks[run_id] = task
        task.add_done_callback(lambda _t: self._tasks.pop(run_id, None))
        return run_id

    async def cancel_pipeline(self, hatchet_run_id: str) -> None:
        task = self._tasks.pop(hatchet_run_id, None)
        if task is not None and not task.done():
            task.cancel()


def _configure_ephemeral_license(modules: tuple[ModuleId, ...]) -> None:
    key = Ed25519PrivateKey.generate()
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_pem = (
        key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )
    now = datetime.now(UTC)
    token = sign_license_token(
        LicenseClaims(
            customer_id="e2e-bank",
            modules=modules,
            issued_at=now - timedelta(hours=1),
            expires_at=now + timedelta(days=30),
        ),
        private_pem,
    )
    os.environ["REPODY_CORE_LICENSE_TOKEN"] = token
    os.environ["REPODY_CORE_LICENSE_PUBLIC_KEY_PEM"] = public_pem


def run_core(port: int, modules: tuple[ModuleId, ...]) -> None:
    os.environ["REPODY_CORE_OIDC_ENABLED"] = "false"
    os.environ["REPODY_CORE_HATCHET_ENABLED"] = "false"
    os.environ["REPODY_CORE_ENABLED_MODULES"] = ",".join(modules)
    _configure_ephemeral_license(modules)

    core_conftest = _load_module(
        "_e2e_core_conftest", _ROOT / "services" / "core" / "tests" / "conftest.py"
    )
    fraud_conftest = _load_module(
        "_e2e_fraud_conftest", _ROOT / "services" / "fraud" / "tests" / "conftest.py"
    )

    from repody_core.app.orchestrator import PipelineOrchestrator

    from repody_core.api import deps
    from repody_core.infra import db
    from repody_core.infra.storage import get_case_storage
    from repody_core.main import create_app
    from repody_fraud.app.service import FraudService

    core_store = core_conftest.InMemoryCoreStore()
    fraud_store = fraud_conftest.InMemoryFraudStore()
    storage = _SharedArtifactStorage()
    fraud_service = FraudService(store=fraud_store, storage=storage)
    orchestrator = PipelineOrchestrator(
        store=core_store,
        invoker=_LocalStageInvoker(fraud_service),
    )
    dispatcher = _InProcessPipelineDispatcher(orchestrator)

    class _PingSession:
        async def execute(self, _stmt: Any) -> Any:
            return None

    @asynccontextmanager
    async def _session_cm():
        await asyncio.sleep(0)
        yield _PingSession()

    db.get_engine = _NoopEngine  # type: ignore[assignment]
    db.get_session_factory = lambda: _session_cm  # type: ignore[assignment]

    app = create_app()
    app.dependency_overrides[deps.get_store] = lambda: core_store
    app.dependency_overrides[deps.get_dispatcher] = lambda: dispatcher
    app.dependency_overrides[deps.get_publisher] = lambda: dispatcher
    app.dependency_overrides[get_case_storage] = lambda: storage
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run repody-core with in-memory stores and in-process Fraud execution."
    )
    parser.add_argument("--service", choices=["core"], default="core")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--modules", type=str, default="idp,fraud")
    args = parser.parse_args()

    raw_mods = [m.strip() for m in args.modules.split(",") if m.strip()]
    valid = tuple(m for m in raw_mods if m in ("idp", "fraud", "operator"))
    run_core(args.port, valid or ("idp", "fraud"))  # type: ignore[arg-type]


if __name__ == "__main__":
    main()
