"""Use cases for domain-agnostic cases and operational platform summaries."""

from repody_common.entitlements import LicenseStatus
from repody_common.ids import new_id
from repody_core.app.ports import CoreStore
from repody_core.schemas.audit import PlatformSummaryResponse
from repody_core.schemas.cases import (
    CaseListResponse,
    CaseResponse,
    CaseStatus,
    CaseStatusFilter,
    CreateCaseRequest,
)
from repody_core.schemas.errors import NotFoundError


def normalize_case_status(status: CaseStatusFilter | None) -> CaseStatus | None:
    """Normalize UI alias ``pending_maker`` to the canonical ``waiting_maker`` status."""
    if status == "pending_maker":
        return "waiting_maker"
    return status


async def create_case(
    store: CoreStore,
    *,
    actor_sub: str,
    account_id: str | None,
    request: CreateCaseRequest,
) -> CaseResponse:
    """Create a case with optional artifacts, JSON payload, or both."""
    scoped_request = request.model_copy(
        update={"account_id": account_id if account_id is not None else request.account_id}
    )
    return await store.create_case(
        case_id=new_id("case"),
        actor_sub=actor_sub,
        request=scoped_request,
    )


async def get_case(store: CoreStore, *, case_id: str, account_id: str | None) -> CaseResponse:
    """Fetch a case scoped to ``account_id`` (or raise 404)."""
    case = await store.get_case(case_id, account=account_id)
    if case is None:
        raise NotFoundError(f"Case {case_id} was not found.")
    return case


async def list_cases(
    store: CoreStore,
    *,
    account_id: str | None,
    status: CaseStatusFilter | None = None,
    q: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> CaseListResponse:
    """List cases visible to ``account_id`` ordered newest first."""
    clean_q = q.strip() if q and q.strip() else None
    return await store.list_cases(
        account=account_id,
        status=normalize_case_status(status),
        q=clean_q,
        limit=limit,
        offset=offset,
    )


async def get_platform_summary(
    store: CoreStore,
    *,
    account_id: str | None,
    license_status: LicenseStatus,
) -> PlatformSummaryResponse:
    """Return operational case/approval/audit counts and verified license status."""
    counts = await store.get_platform_counts(account=account_id)
    return PlatformSummaryResponse(
        total_cases=counts.total_cases,
        pending_maker=counts.pending_maker,
        waiting_checker=counts.waiting_checker,
        approved=counts.approved,
        rejected=counts.rejected,
        returned_to_maker=counts.returned_to_maker,
        audit_events_total=counts.audit_events_total,
        license_status=license_status,
    )
