"""Swappable protocol ports shared across Repody services."""

from typing import Protocol

from repody_common.entitlements import EntitlementState


class EntitlementProvider(Protocol):
    """Source of verified module entitlements for API and UI gating."""

    def current(self) -> EntitlementState: ...
