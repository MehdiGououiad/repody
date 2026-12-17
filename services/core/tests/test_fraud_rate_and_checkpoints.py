"""Tests for Core's per-account Fraud scan rate guard and daily audit checkpoint anchoring."""

import asyncio
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import select

from repody_core.api.deps import (
    get_case_storage,
    get_dispatcher,
    get_entitlement_provider,
    get_store,
    optional_user,
)
from repody_core.domain.identity import CoreUser
from repody_core.infra.entitlements import EnvEntitlementProvider
from repody_core.infra.models import AuditCheckpoint, Case
from repody_core.main import create_app
from repody_core.schemas.cases import CreateCaseRequest
from repody_core.settings import get_settings


async def test_fraud_scan_hourly_rate_guard_and_idempotency(
    core_store: Any,
    core_gateway: Any,
    core_storage: Any,
    entitlement_factory: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    license_fixture = entitlement_factory(("idp", "fraud"))
    settings = get_settings()
    monkeypatch.setattr(settings, "license_token", SecretStr(license_fixture.token))
    monkeypatch.setattr(settings, "license_public_key_pem", license_fixture.public_pem)
    monkeypatch.setattr(settings, "enabled_modules", None)
    monkeypatch.setattr(settings, "fraud_scans_per_hour", 2)
    entitlements = EnvEntitlementProvider()

    current_user = CoreUser(
        subject="alice",
        client="client-rate",
        roles=frozenset({"operator"}),
    )

    app = create_app()
    app.dependency_overrides[get_store] = lambda: core_store
    app.dependency_overrides[get_dispatcher] = lambda: core_gateway
    app.dependency_overrides[get_case_storage] = lambda: core_storage
    app.dependency_overrides[get_entitlement_provider] = lambda: entitlements
    app.dependency_overrides[optional_user] = lambda: current_user

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for idx in range(2):
            res = await client.post(
                "/v1/fraud/scans",
                headers={"Idempotency-Key": f"idem-{idx}"},
                files={"files": ("doc.pdf", b"%PDF-1.4 sample", "application/pdf")},
            )
            assert res.status_code == 202

        # Third distinct scan in the same hour is rate-limited (429).
        blocked = await client.post(
            "/v1/fraud/scans",
            headers={"Idempotency-Key": "idem-3"},
            files={"files": ("doc.pdf", b"%PDF-1.4 sample", "application/pdf")},
        )
        assert blocked.status_code == 429
        assert 1 <= int(blocked.headers["Retry-After"]) <= 3600
        assert "limit" in blocked.json()["detail"].lower()
        assert blocked.headers["Retry-After"] in blocked.json()["detail"]

        # Idempotent retry of an existing key still succeeds even while at limit.
        replay = await client.post(
            "/v1/fraud/scans",
            headers={"Idempotency-Key": "idem-0"},
            files={"files": ("doc.pdf", b"%PDF-1.4 sample", "application/pdf")},
        )
        assert replay.status_code == 202

        # Another tenant is unaffected.
        current_user = CoreUser(
            subject="bob",
            client="client-other",
            roles=frozenset({"operator"}),
        )
        other = await client.post(
            "/v1/fraud/scans",
            files={"files": ("doc.pdf", b"%PDF-1.4 sample", "application/pdf")},
        )
        assert other.status_code == 202

        # Platform admins bypass the per-account hourly cap.
        current_user = CoreUser(
            subject="platform-admin",
            roles=frozenset({"platform_admin"}),
        )
        admin_scan = await client.post(
            "/v1/fraud/scans",
            files={"files": ("doc.pdf", b"%PDF-1.4 sample", "application/pdf")},
        )
        assert admin_scan.status_code == 202


@pytest.mark.parametrize(
    ("second_key", "second_pdf", "expected_status"),
    [
        ("second", b"%PDF-1.4 sample", 429),
        ("first", b"%PDF-1.4 sample", 202),
        ("first", b"%PDF-1.4 changed", 422),
    ],
)
async def test_concurrent_fraud_admission(
    core_store: Any,
    db_session: Any,
    core_gateway: Any,
    core_storage: Any,
    entitlement_factory: Any,
    monkeypatch: pytest.MonkeyPatch,
    second_key: str,
    second_pdf: bytes,
    expected_status: int,
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "fraud_scans_per_hour", 1)
    app = create_app()
    # Neither request can finish before both have passed the upload preflight.
    ready = asyncio.Barrier(2)
    put = core_storage.put

    async def simultaneous_upload(key: str, data: bytes, mime_type: str) -> str:
        async with asyncio.timeout(10):
            await ready.wait()
        return await put(key, data, mime_type)

    monkeypatch.setattr(core_storage, "put", simultaneous_upload)
    # Keep the real request-scoped store so concurrent requests use separate transactions.
    app.dependency_overrides[get_dispatcher] = lambda: core_gateway
    app.dependency_overrides[get_case_storage] = lambda: core_storage
    entitlements = entitlement_factory(("fraud",))
    app.dependency_overrides[get_entitlement_provider] = lambda: entitlements
    app.dependency_overrides[optional_user] = lambda: CoreUser(
        subject="alice", client="client-race", roles=frozenset({"operator"})
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        replies = await asyncio.gather(
            *(
                client.post(
                    "/v1/fraud/scans",
                    headers={"Idempotency-Key": key},
                    files={"files": ("doc.pdf", content, "application/pdf")},
                )
                for key, content in (("first", b"%PDF-1.4 sample"), (second_key, second_pdf))
            )
        )
        assert sorted(r.status_code for r in replies) == [202, expected_status]
        assert len({r.json()["id"] for r in replies if r.status_code == 202}) == 1
        assert len(core_gateway.dispatched) == len(core_storage.objects) == 1
        case_id = core_gateway.dispatched[0].case.case_id
        assert list(await db_session.scalars(select(Case.id))) == [case_id]
        await core_store.set_pipeline_status(core_gateway.dispatched[0].pipeline_run_id, "done")
        url = f"/v1/cases/{case_id}/pipelines"
        body = {"stages": [{"kind": "fraud_pre_check"}]}
        blocked = await client.post(url, json=body)
        assert blocked.status_code == 429
        assert 1 <= int(blocked.headers["Retry-After"]) <= 3600
        assert len((await client.get(url)).json()) == 1
        monkeypatch.setattr(settings, "fraud_scans_per_hour", 0)
        assert (await client.post(url, json=body)).status_code == 202


async def test_anchor_audit_checkpoints_tracks_per_chain_tips_idempotently(
    core_store: Any,
    db_session: Any,
) -> None:
    await core_store.create_case(
        case_id="case-chk-a1",
        actor_sub="maker-a",
        request=CreateCaseRequest(account_id="acc-alpha"),
    )
    await core_store.create_case(
        case_id="case-chk-b1",
        actor_sub="maker-b",
        request=CreateCaseRequest(account_id="acc-beta"),
    )

    first = await core_store.anchor_audit_checkpoints()
    by_chain = {item["chain_key"]: item for item in first}
    assert {"acc-alpha", "acc-beta"} <= set(by_chain)
    assert by_chain["acc-alpha"]["up_to_seq"] == 1
    assert by_chain["acc-beta"]["up_to_seq"] == 1

    # Running again without new events writes no duplicate checkpoints.
    assert await core_store.anchor_audit_checkpoints() == []

    # Appending one event to acc-alpha advances only acc-alpha's checkpoint.
    await core_store.create_case(
        case_id="case-chk-a2",
        actor_sub="maker-a",
        request=CreateCaseRequest(account_id="acc-alpha"),
    )
    second = await core_store.anchor_audit_checkpoints()
    assert len(second) == 1
    assert second[0]["chain_key"] == "acc-alpha"
    assert second[0]["up_to_seq"] == 2
    assert second[0]["tip_hash"] != by_chain["acc-alpha"]["tip_hash"]

    rows = list(await db_session.scalars(select(AuditCheckpoint)))
    assert len(rows) == 3
