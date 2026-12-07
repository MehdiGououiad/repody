"""Tests for Core's per-account Fraud scan rate guard and daily audit checkpoint anchoring."""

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
from repody_core.infra.models import AuditCheckpoint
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
        assert "limit" in blocked.json()["detail"].lower()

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
