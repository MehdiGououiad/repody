"""Regulatory audit trail and health schemas."""

from datetime import datetime
from typing import Any, Literal

from repody_common.entitlements import LicenseStatus, ModuleId
from repody_common.models import ApiModel


class AuditEventResponse(ApiModel):
    """One entry in the SHA-256 hash-chained audit ledger."""

    seq: int
    chain_key: str = "__platform__"
    chain_seq: int = 0
    id: str
    actor_sub: str
    account_id: str | None
    module: str
    action: str
    resource_id: str
    detail: dict[str, Any]
    prev_hash: str
    event_hash: str
    created_at: datetime


class AuditChainVerificationResponse(ApiModel):
    """Result of verifying the hash chain over stored audit events."""

    valid: bool
    checked_count: int
    first_broken_id: str | None = None


class CoreHealthResponse(ApiModel):
    """Service liveness/readiness report."""

    status: Literal["ok", "degraded"]
    database: bool | None = None
    oidc_enabled: bool = False


class PlatformModulesResponse(ApiModel):
    """Installation-wide module availability with no customer or license details."""

    status: LicenseStatus
    modules: tuple[ModuleId, ...]


class ActorResponse(ApiModel):
    """Authenticated caller and platform capabilities in Core."""

    subject: str
    can_edit_workflows: bool = False
    can_manage_clients: bool = False


class PlatformCounts(ApiModel):
    """Operational SQL counts scoped to an account or the entire platform."""

    total_cases: int = 0
    pending_maker: int = 0
    waiting_checker: int = 0
    approved: int = 0
    rejected: int = 0
    returned_to_maker: int = 0
    audit_events_total: int = 0


class PlatformSummaryResponse(PlatformCounts):
    """Operational summary counts and verified offline license status."""

    license_status: LicenseStatus
