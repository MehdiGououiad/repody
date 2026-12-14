"""Typed platform capability descriptors and effective availability responses."""

from typing import Literal

from repody_common.entitlements import LicenseStatus
from repody_common.models import ApiModel

MeteringUnit = Literal["page", "none"]
AvailabilityReason = Literal[
    "available",
    "not_installed",
    "unlicensed",
    "license_expired",
    "license_invalid",
    "license_unconfigured",
]


class CapabilitySpec(ApiModel):
    """Static descriptor for a registered worker capability (never grants authority)."""

    id: str
    version: str
    supported_inputs: tuple[str, ...]
    supported_outputs: tuple[str, ...]
    actions: tuple[str, ...]
    stage_kinds: tuple[str, ...]
    metering_unit: MeteringUnit
    requires_documents: bool = True


class EffectiveCapability(CapabilitySpec):
    """Capability descriptor paired with its effective runtime availability."""

    available: bool
    availability_reason: AvailabilityReason


class PlatformCapabilitiesResponse(ApiModel):
    """Effective capability catalog served by Core for navigation, launch, and discovery."""

    status: LicenseStatus
    capabilities: list[EffectiveCapability]
