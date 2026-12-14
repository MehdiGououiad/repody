"""Tests for Core effective capability registry across deployment profiles and synthetic capabilities."""

from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from repody_common.entitlements import EntitlementState, LicenseStatus
from repody_core.api.deps import get_entitlement_provider
from repody_core.app.capabilities import BUILTIN_CAPABILITIES, resolve_effective_capabilities
from repody_core.infra.entitlements import EnvEntitlementProvider
from repody_core.main import create_app
from repody_core.schemas.capabilities import CapabilitySpec
from repody_core.settings import get_settings


def test_capability_profiles_none_idp_fraud_and_combined() -> None:
    both = EntitlementState(status="active", modules=("idp", "fraud"))

    combined = resolve_effective_capabilities(both, installed_modules=("idp", "fraud"))
    assert [(c.id, c.available, c.availability_reason) for c in combined.capabilities] == [
        ("idp", True, "available"),
        ("fraud", True, "available"),
    ]
    assert {c.id: c.metering_unit for c in combined.capabilities} == {
        "idp": "page",
        "fraud": "none",
    }

    idp_only = resolve_effective_capabilities(both, installed_modules=("idp",))
    assert [(c.id, c.available, c.availability_reason) for c in idp_only.capabilities] == [
        ("idp", True, "available"),
        ("fraud", False, "not_installed"),
    ]

    fraud_only = resolve_effective_capabilities(both, installed_modules=("fraud",))
    assert [(c.id, c.available, c.availability_reason) for c in fraud_only.capabilities] == [
        ("idp", False, "not_installed"),
        ("fraud", True, "available"),
    ]

    core_only = resolve_effective_capabilities(both, installed_modules=())
    assert [(c.id, c.available, c.availability_reason) for c in core_only.capabilities] == [
        ("idp", False, "not_installed"),
        ("fraud", False, "not_installed"),
    ]

    unlicensed_fraud = resolve_effective_capabilities(
        EntitlementState(status="active", modules=("idp",)),
        installed_modules=("idp", "fraud"),
    )
    assert [(c.id, c.available, c.availability_reason) for c in unlicensed_fraud.capabilities] == [
        ("idp", True, "available"),
        ("fraud", False, "unlicensed"),
    ]


@pytest.mark.parametrize(
    ("status", "expected_reason"),
    [
        ("expired", "license_expired"),
        ("invalid", "license_invalid"),
        ("unconfigured", "license_unconfigured"),
    ],
)
def test_non_operational_license_marks_capabilities_unavailable(
    status: LicenseStatus, expected_reason: str
) -> None:
    resolved = resolve_effective_capabilities(
        EntitlementState(status=status, modules=()),
        installed_modules=("idp", "fraud"),
    )
    assert resolved.status == status
    assert all(
        not c.available and c.availability_reason == expected_reason for c in resolved.capabilities
    )


def test_synthetic_third_capability_resolves_without_generic_code_changes() -> None:
    classifier = CapabilitySpec(
        id="classification",
        version="1.0",
        supported_inputs=("application/json", "text/plain"),
        supported_outputs=("classification_label",),
        actions=("classification:run",),
        stage_kinds=("classify",),
        metering_unit="none",
        requires_documents=False,
    )
    entitlement = EntitlementState(status="active", modules=("idp", "fraud"))
    resolved = resolve_effective_capabilities(
        entitlement,
        installed_modules=("idp", "fraud", "classification"),
        registry=(*BUILTIN_CAPABILITIES, classifier),
        licensed_ids=("idp", "fraud", "classification"),
    )
    by_id = {item.id: item for item in resolved.capabilities}
    assert set(by_id) == {"idp", "fraud", "classification"}
    assert by_id["classification"].available is True
    assert by_id["classification"].availability_reason == "available"
    assert by_id["classification"].metering_unit == "none"
    assert by_id["classification"].requires_documents is False
    assert by_id["classification"].supported_inputs == ("application/json", "text/plain")

    uninstalled = resolve_effective_capabilities(
        entitlement,
        installed_modules=("idp",),
        registry=(*BUILTIN_CAPABILITIES, classifier),
        licensed_ids=("idp", "classification"),
    )
    assert {item.id: item.availability_reason for item in uninstalled.capabilities} == {
        "idp": "available",
        "fraud": "not_installed",
        "classification": "not_installed",
    }


async def test_platform_capabilities_endpoint_reflects_license_and_deployment(
    entitlement_factory: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    license_fixture = entitlement_factory(("idp", "fraud"))
    settings = get_settings()
    monkeypatch.setattr(settings, "license_token", SecretStr(license_fixture.token))
    monkeypatch.setattr(settings, "license_public_key_pem", license_fixture.public_pem)
    monkeypatch.setattr(settings, "enabled_modules", ("fraud",))

    app = create_app()
    app.dependency_overrides[get_entitlement_provider] = EnvEntitlementProvider

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/v1/platform/capabilities", headers={"X-Dev-User": "alice"})
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "active"
        by_id = {item["id"]: item for item in body["capabilities"]}
        assert by_id["fraud"]["available"] is True
        assert by_id["fraud"]["availability_reason"] == "available"
        assert by_id["fraud"]["metering_unit"] == "none"
        assert by_id["idp"]["available"] is False
        assert by_id["idp"]["availability_reason"] == "not_installed"
        assert by_id["idp"]["metering_unit"] == "page"
