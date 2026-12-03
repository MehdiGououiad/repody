"""Pytest setup for ``repody-core``: a migrated Postgres per test session, and test doubles for
Hatchet, object storage and the licence.

Tests use the real ``SqlCoreStore`` on a database created for the session (from
``REPODY_TEST_POSTGRES_URL``, a server URL whose database part is ignored) and emptied before each
test, so they exercise the same SQL, constraints and locks as production.
"""

import os
from uuid import uuid4

from sqlalchemy.engine import make_url

# Before any ``repody_core`` import: its settings are read once and cached.
_ADMIN_URL = make_url(
    os.environ.get("REPODY_TEST_POSTGRES_URL")
    or "postgresql+asyncpg://audit:audit-local-dev@127.0.0.1:5432/postgres"  # the dev stack
).set(database="postgres")
_TEST_DB = f"repody_core_test_{uuid4().hex}"
os.environ["REPODY_CORE_DATABASE_URL"] = _ADMIN_URL.set(database=_TEST_DB).render_as_string(
    hide_password=False
)

import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import asyncpg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.contracts import FourEyesApprovalEvent
from repody_common.entitlements import (
    EntitlementState,
    LicenseClaims,
    ModuleId,
    sign_license_token,
    verify_license_token,
)
from repody_core.infra import db
from repody_core.infra.repository import SqlCoreStore
from repody_core.schemas.pipelines import PipelineTaskInput

_CORE = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
async def database() -> AsyncIterator[None]:
    """Create and migrate this session's database; drop only that database afterwards."""
    admin_dsn = _ADMIN_URL.set(drivername="postgresql").render_as_string(hide_password=False)
    admin = await asyncpg.connect(admin_dsn)
    try:
        await admin.execute(f'CREATE DATABASE "{_TEST_DB}"')
    finally:
        await admin.close()
    try:
        migrate = [sys.executable, "-m", "alembic", "upgrade", "head"]
        await asyncio.to_thread(subprocess.run, migrate, cwd=_CORE, check=True)
        yield
    finally:
        await db.get_engine().dispose()
        admin = await asyncpg.connect(admin_dsn)
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{_TEST_DB}" WITH (FORCE)')
        finally:
            await admin.close()


@pytest.fixture
async def db_session(database: None) -> AsyncIterator[AsyncSession]:
    """A session on an empty database: tests read and change rows through it directly."""
    async with db.get_engine().begin() as conn:
        tables = ", ".join(t.name for t in reversed(db.Base.metadata.sorted_tables))
        await conn.execute(text(f"TRUNCATE {tables} CASCADE"))
    async with db.get_session_factory()() as session:
        yield session


@pytest.fixture
def core_store(db_session: AsyncSession) -> SqlCoreStore:
    """The production store."""
    return SqlCoreStore(db_session)


class FakeHatchetGateway:
    """Captures emitted approval events, dispatched pipelines, and cancellations."""

    def __init__(self) -> None:
        self.events: list[FourEyesApprovalEvent] = []
        self.dispatched: list[PipelineTaskInput] = []
        self.cancelled: list[str] = []

    async def publish_approval_decision(self, event: FourEyesApprovalEvent) -> None:
        self.events.append(event)

    async def dispatch_pipeline(self, task_input: PipelineTaskInput) -> str | None:
        self.dispatched.append(task_input)
        return f"hatchet-{len(self.dispatched)}"

    async def cancel_pipeline(self, hatchet_run_id: str) -> None:
        self.cancelled.append(hatchet_run_id)


class InMemoryCaseStorage:
    """In-memory ``CaseArtifactStorage`` test double."""

    def __init__(self, *, bucket: str = "audit-documents") -> None:
        self.bucket = bucket
        self.objects: dict[tuple[str, str], tuple[bytes, str]] = {}
        self.deleted_keys: list[str] = []

    async def put(self, key: str, data: bytes, mime_type: str) -> str:
        self.objects[(self.bucket, key)] = (data, mime_type)
        return self.bucket

    async def get(
        self,
        key: str,
        *,
        bucket: str | None = None,
        max_bytes: int | None = None,
    ) -> bytes:
        target_bucket = bucket or self.bucket
        data, _ = self.objects[(target_bucket, key)]
        if max_bytes is not None and len(data) > max_bytes:
            raise ValueError("Artifact exceeds the read limit.")
        return data

    async def delete(self, key: str) -> None:
        self.deleted_keys.append(key)
        self.objects.pop((self.bucket, key), None)


class StaticEntitlementProvider:
    """Offline Ed25519 entitlement provider backed by a test keypair."""

    def __init__(self, modules: tuple[ModuleId, ...] = ("idp", "fraud")) -> None:
        key = Ed25519PrivateKey.generate()
        private_pem = key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode()
        self.public_pem = (
            key.public_key()
            .public_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            .decode()
        )
        now = datetime.now(UTC)
        self.token = sign_license_token(
            LicenseClaims(
                customer_id="bank-atlas",
                modules=modules,
                issued_at=now - timedelta(hours=1),
                expires_at=now + timedelta(days=90),
            ),
            private_pem,
        )

    def current(self) -> EntitlementState:
        return verify_license_token(self.token, self.public_pem)


@pytest.fixture
def core_gateway() -> FakeHatchetGateway:
    return FakeHatchetGateway()


@pytest.fixture
def core_storage() -> InMemoryCaseStorage:
    return InMemoryCaseStorage()


@pytest.fixture
def entitlement_factory() -> Callable[[tuple[ModuleId, ...]], StaticEntitlementProvider]:
    def _build(modules: tuple[ModuleId, ...] = ("idp", "fraud")) -> StaticEntitlementProvider:
        return StaticEntitlementProvider(modules=modules)

    return _build
