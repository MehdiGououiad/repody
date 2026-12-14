"""Typed capability registry and runtime availability resolution.

Keeps capability metadata in one Core allowlist so navigation, launch, and workflow
selection can derive effective availability without hard-coding module checks across
surfaces. Metadata describes what an adapter handles; Core RBAC and entitlements
remain the sole authority.
"""

from collections.abc import Collection, Sequence

from repody_common.entitlements import EntitlementState, LicenseStatus
from repody_core.schemas.capabilities import (
    AvailabilityReason,
    CapabilitySpec,
    EffectiveCapability,
    PlatformCapabilitiesResponse,
)

DOCUMENT_INPUT_MIMES: tuple[str, ...] = (
    "application/pdf",
    "image/png",
    "image/jpeg",
    "image/webp",
)

BUILTIN_CAPABILITIES: tuple[CapabilitySpec, ...] = (
    CapabilitySpec(
        id="idp",
        version="1.0",
        supported_inputs=DOCUMENT_INPUT_MIMES,
        supported_outputs=("json_report",),
        actions=("workflow:author", "workflow:run"),
        stage_kinds=("idp_workflow", "idp_documents"),
        metering_unit="page",
        requires_documents=True,
    ),
    CapabilitySpec(
        id="fraud",
        version="1.0",
        supported_inputs=DOCUMENT_INPUT_MIMES,
        supported_outputs=("fraud_findings", "page_preview"),
        actions=("fraud:scan", "fraud:review"),
        stage_kinds=("fraud_pre_check", "fraud_post_verify", "fraud_scan"),
        metering_unit="none",
        requires_documents=True,
    ),
)

_UNAVAILABLE_LICENSE_REASONS: dict[LicenseStatus, AvailabilityReason] = {
    "expired": "license_expired",
    "invalid": "license_invalid",
    "unconfigured": "license_unconfigured",
}


def _availability_reason(
    capability_id: str,
    *,
    entitlement: EntitlementState,
    installed: Collection[str] | None,
    licensed: Collection[str],
) -> AvailabilityReason:
    if installed is not None and capability_id not in installed:
        return "not_installed"
    if not entitlement.is_operational:
        return _UNAVAILABLE_LICENSE_REASONS.get(entitlement.status, "unlicensed")
    if capability_id not in licensed:
        return "unlicensed"
    return "available"


def resolve_effective_capabilities(
    entitlement: EntitlementState,
    *,
    installed_modules: Collection[str] | None = None,
    registry: Sequence[CapabilitySpec] = BUILTIN_CAPABILITIES,
    licensed_ids: Collection[str] | None = None,
) -> PlatformCapabilitiesResponse:
    """Resolve effective availability for every registered capability."""
    effective_licensed: Collection[str] = (
        entitlement.modules if licensed_ids is None else licensed_ids
    )
    items: list[EffectiveCapability] = []
    for spec in registry:
        reason = _availability_reason(
            spec.id,
            entitlement=entitlement,
            installed=installed_modules,
            licensed=effective_licensed,
        )
        items.append(
            EffectiveCapability(
                **spec.model_dump(),
                available=reason == "available",
                availability_reason=reason,
            )
        )
    return PlatformCapabilitiesResponse(status=entitlement.status, capabilities=items)
