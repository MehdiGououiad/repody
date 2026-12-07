"""Real Hatchet embedded engine test: validates Core workflow registration and CEL expressions.

Runs on Linux CI (``REPODY_TEST_HATCHET_EMBEDDED=1``) against the real ``hatchet-embedded`` engine
backed by an ephemeral Postgres database. Skipped by default on local/non-Linux runs.
"""

from __future__ import annotations

import os
import sys
from contextlib import suppress
from datetime import timedelta
from urllib.parse import urlparse
from uuid import uuid4

import asyncpg
import pytest
from hatchet_sdk import (
    ClientConfig,
    ConcurrencyExpression,
    ConcurrencyLimitStrategy,
    DesiredWorkerLabel,
    Hatchet,
)
from hatchet_sdk.config import EmbeddedHatchetConfig

from repody_core.worker import (
    anchor_audit_checkpoints,
    build_pipeline_workflows,
    prune_access_requests,
)

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or os.environ.get("REPODY_TEST_HATCHET_EMBEDDED") != "1",
    reason="Real Hatchet embedded engine test runs on Linux CI (REPODY_TEST_HATCHET_EMBEDDED=1).",
)


def _sync_pg_url(async_url: str, db_name: str) -> str:
    parsed = urlparse(async_url.replace("postgresql+asyncpg://", "postgresql://"))
    auth = parsed.username or "repody"
    if parsed.password:
        auth = f"{auth}:{parsed.password}"
    host = parsed.hostname or "localhost"
    port = parsed.port or 5432
    return f"postgresql://{auth}@{host}:{port}/{db_name}?sslmode=disable"


async def test_core_workflows_register_cleanly_on_embedded_hatchet() -> None:
    admin_url = os.environ.get(
        "REPODY_TEST_POSTGRES_URL",
        "postgresql+asyncpg://repody@localhost:5432/postgres",
    )
    db_name = f"hatchet_emb_{uuid4().hex[:10]}"
    admin_conn = await asyncpg.connect(admin_url.replace("postgresql+asyncpg://", "postgresql://"))
    try:
        await admin_conn.execute(f'CREATE DATABASE "{db_name}"')
    finally:
        await admin_conn.close()

    client: Hatchet | None = None
    try:
        config = ClientConfig(
            embedded=EmbeddedHatchetConfig(
                database_url=_sync_pg_url(admin_url, db_name),
                start_api=False,
                ready_timeout_seconds=90,
            )
        )
        client = Hatchet.from_embedded(config)
        core_pool = [DesiredWorkerLabel(key="pool", value="core", required=True)]
        workflows = [
            *build_pipeline_workflows(client),
            client.task(
                name="core.prune_access_requests",
                on_crons=["13 3 * * *"],
                execution_timeout=timedelta(minutes=2),
                concurrency=ConcurrencyExpression(
                    expression="'core-prune-access-requests'",
                    max_runs=1,
                    limit_strategy=ConcurrencyLimitStrategy.CANCEL_NEWEST,
                ),
                desired_worker_labels=core_pool,
            )(prune_access_requests),
            client.task(
                name="core.anchor_audit_checkpoints",
                on_crons=["17 2 * * *"],
                execution_timeout=timedelta(minutes=2),
                concurrency=ConcurrencyExpression(
                    expression="'core-anchor-audit-checkpoints'",
                    max_runs=1,
                    limit_strategy=ConcurrencyLimitStrategy.CANCEL_NEWEST,
                ),
                desired_worker_labels=core_pool,
            )(anchor_audit_checkpoints),
        ]
        worker = client.worker(
            "repody-core-embedded-test",
            slots=2,
            durable_slots=2,
            labels={"pool": "core", "core-credit-reservations": 1},
            workflows=workflows,
        )
        # Registers every workflow against the real Hatchet engine, validating CEL expressions,
        # crons, idempotency keys, durable task eviction policies, and worker labels.
        for wf in workflows:
            await worker.aio_register_workflow(wf)
    finally:
        if client is not None:
            with suppress(Exception):
                await client.aio_stop_embedded()
        admin_conn = await asyncpg.connect(
            admin_url.replace("postgresql+asyncpg://", "postgresql://")
        )
        try:
            await admin_conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1",
                db_name,
            )
            await admin_conn.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
        finally:
            await admin_conn.close()
