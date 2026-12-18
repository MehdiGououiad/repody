"""Regulatory audit trail and health schemas."""

from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from repody_common.entitlements import LicenseStatus, ModuleId
from repody_common.models import ApiModel
from repody_core.domain.identity import Permission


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
    storage: bool | None = None
    hatchet: bool | None = None
    oidc_enabled: bool = False


class PlatformModulesResponse(ApiModel):
    """Installation-wide module availability with no customer or license details."""

    status: LicenseStatus
    modules: tuple[ModuleId, ...]


class ActorResponse(ApiModel):
    """Authenticated caller and what Core lets them do (the web app shows only those actions)."""

    subject: str
    account_id: str | None
    permissions: list[Permission]


class PersonResponse(ApiModel):
    """Someone named by their id in the audit trail or an approval."""

    id: str
    name: str


class PlatformCounts(ApiModel):
    """How many cases are in each state, for an account or the entire platform."""

    total_cases: int = 0
    pending_maker: int = Field(
        default=0, description="Waiting for a Maker, returned ones included."
    )
    waiting_checker: int = 0
    approved: int = 0
    rejected: int = 0
    resolved_cases: int = 0
    audit_events_total: int = 0


class PlatformSummaryResponse(PlatformCounts):
    """Operational summary counts and verified offline license status."""

    license_status: LicenseStatus
