"""Four-Eyes (Maker-Checker) approval use cases and audit verification."""

from copy import deepcopy
from datetime import UTC, datetime
from typing import Any, cast

import structlog

from repody_common.contracts import FourEyesApprovalEvent
from repody_common.ids import new_id
from repody_core.app.ports import CoreStore, EventPublisher
from repody_core.domain.errors import (
    ConflictError,
    FourEyesViolationError,
    InvalidInputError,
    NotFoundError,
)
from repody_core.domain.hashing import (
    GENESIS_HASH,
    AuditChainItem,
    canonical_sha256,
    verify_audit_chain,
)
from repody_core.domain.lifecycle import assert_approval_transition
from repody_core.schemas.approvals import (
    ApprovalListResponse,
    ApprovalStatus,
    ApprovalStatusFilter,
    ApprovalTaskResponse,
    CheckerDecisionRequest,
    CreateApprovalRequest,
    MakerSubmitRequest,
)
from repody_core.schemas.audit import AuditChainVerificationResponse, AuditEventResponse

log = structlog.get_logger(__name__)


def _apply_field_override_in_place(
    target: dict[str, Any],
    field_path: str,
    after_value: Any,
) -> Any:
    """Mutate ``target`` in place at ``field_path`` and return a copy of the replaced value."""
    parts = field_path.split(".")
    if not field_path or any(not part for part in parts):
        raise InvalidInputError(f"Override path {field_path!r} has an empty segment.")

    cursor: Any = target
    for depth, segment in enumerate(parts):
        last = depth == len(parts) - 1
        where = ".".join(parts[: depth + 1])
        if isinstance(cursor, list):
            items = cast(list[Any], cursor)
            if not segment.isdigit() or int(segment) >= len(items):
                raise InvalidInputError(f"Override path {where!r} is not an item of the list.")
            index = int(segment)
            if last:
                before_value = deepcopy(items[index])
                items[index] = deepcopy(after_value)
                return before_value
            cursor = items[index]
        elif isinstance(cursor, dict):
            fields = cast(dict[str, Any], cursor)
            if last:
                before_value = deepcopy(fields.get(segment))
                fields[segment] = deepcopy(after_value)
                return before_value
            if segment not in fields:
                raise InvalidInputError(f"Override path {where!r} does not exist.")
            cursor = fields[segment]
        else:
            raise InvalidInputError(f"Override path {where!r} goes inside a single value.")
    raise AssertionError("unreachable: the loop returns on the last segment")


def apply_field_override(
    snapshot: dict[str, Any],
    field_path: str,
    after_value: Any,
) -> tuple[dict[str, Any], Any]:
    """Return a copy of ``snapshot`` with ``field_path`` set, and the value it replaced.

    The path is dot-separated (``invoice.total``, ``line_items.0.amount``): a segment names a key
    of an object or, when the parent is a list, an index into it. Every parent must already exist,
    so a correction never rebuilds the extracted data; the last key of an object may be new (a
    field the extraction missed).
    """
    updated = deepcopy(snapshot)
    before_value = _apply_field_override_in_place(updated, field_path, after_value)
    return updated, before_value


async def create_approval(
    store: CoreStore,
    *,
    actor_sub: str,
    account_id: str | None,
    request: CreateApprovalRequest,
) -> ApprovalTaskResponse:
    """Open a Four-Eyes approval checkpoint for an existing case."""
    case = await store.get_case(request.case_id, account=account_id)
    if case is None:
        raise NotFoundError(f"Case {request.case_id} was not found.")

    payload_sha256 = canonical_sha256(request.payload_snapshot)
    return await store.create_approval(
        approval_id=new_id("apr"),
        case_id=case.id,
        stage_name=request.stage_name,
        payload_snapshot=request.payload_snapshot,
        payload_sha256=payload_sha256,
        actor_sub=actor_sub,
        account_id=case.account_id,
    )


async def get_approval(
    store: CoreStore,
    *,
    approval_id: str,
    account_id: str | None,
) -> ApprovalTaskResponse:
    """Fetch an approval task scoped to the caller's account."""
    task = await store.get_approval(approval_id)
    if task is None:
        raise NotFoundError(f"Approval {approval_id} was not found.")
    case = await store.get_case(task.case_id, account=account_id)
    if case is None:
        raise NotFoundError(f"Approval {approval_id} was not found.")
    return task


async def submit_maker_review(
    store: CoreStore,
    *,
    approval_id: str,
    maker_sub: str,
    account_id: str | None,
    request: MakerSubmitRequest,
) -> ApprovalTaskResponse:
    """Apply optional audited overrides as Maker and advance to ``waiting_checker``."""
    task = await get_approval(store, approval_id=approval_id, account_id=account_id)
    try:
        assert_approval_transition(task.status, "waiting_checker")
    except ValueError as exc:
        raise ConflictError(str(exc)) from exc

    snapshot = deepcopy(task.payload_snapshot)
    recorded_overrides = []
    for item in request.overrides:
        before_value = _apply_field_override_in_place(snapshot, item.field_path, item.after_value)
        recorded_overrides.append((item, before_value))

    case = await store.get_case(task.case_id, account=account_id)
    return await store.apply_maker_review(
        approval_id=task.id,
        expected_updated_at=task.updated_at,
        maker_sub=maker_sub,
        next_status="waiting_checker",
        case_status="waiting_checker",
        updated_snapshot=snapshot,
        payload_sha256=canonical_sha256(snapshot),
        overrides=recorded_overrides,
        note=request.note,
        account_id=case.account_id if case else None,
    )


async def submit_checker_decision(
    store: CoreStore,
    publisher: EventPublisher,
    *,
    approval_id: str,
    checker_sub: str,
    account_id: str | None,
    request: CheckerDecisionRequest,
) -> ApprovalTaskResponse:
    """Record the Checker's independent decision and resume Hatchet if waiting."""
    task = await get_approval(store, approval_id=approval_id, account_id=account_id)
    if task.status != "waiting_checker" or task.maker_sub is None:
        raise ConflictError("Approval is not ready for Checker review.")
    if request.expected_updated_at is not None and request.expected_updated_at != task.updated_at:
        raise ConflictError("Approval changed during review. Reload it before trying again.")
    if checker_sub == task.maker_sub:
        raise FourEyesViolationError()

    try:
        assert_approval_transition(task.status, request.decision)
    except ValueError as exc:
        raise ConflictError(str(exc)) from exc

    case_status = {
        "approved": "approved",
        "rejected": "rejected",
        "returned_to_maker": "waiting_maker",
    }[request.decision]

    case = await store.get_case(task.case_id, account=account_id)
    updated = await store.apply_checker_decision(
        approval_id=task.id,
        expected_updated_at=task.updated_at,
        checker_sub=checker_sub,
        decision=request.decision,
        next_status=request.decision,
        case_status=case_status,  # type: ignore[arg-type]
        note=request.note,
        account_id=case.account_id if case else None,
    )

    event = FourEyesApprovalEvent(
        approval_id=updated.id,
        case_id=updated.case_id,
        payload_sha256=updated.payload_sha256,
        maker_sub=task.maker_sub,
        checker_sub=checker_sub,
        decision=request.decision,
        note=request.note,
        decided_at=updated.checker_decided_at or datetime.now(UTC),
    )
    try:
        await publisher.publish_approval_decision(event)
        await store.mark_decision_event_pushed(updated.id, event.decided_at)
    except Exception:
        # The decision is committed: the upkeep cron pushes its event within a minute.
        log.warning("approval_notification_failed", approval_id=updated.id)
    return updated


def normalize_approval_status(status: ApprovalStatusFilter | None) -> ApprovalStatus | None:
    """Normalize UI alias ``pending_maker`` to the canonical ``waiting_maker`` status."""
    if status == "pending_maker":
        return "waiting_maker"
    return status


async def list_approvals(
    store: CoreStore,
    *,
    account_id: str | None,
    status: ApprovalStatusFilter | None = None,
    limit: int = 25,
    offset: int = 0,
) -> ApprovalListResponse:
    """List Four-Eyes approval tasks visible to ``account_id`` ordered newest first."""
    return await store.list_approvals(
        account=account_id,
        status=normalize_approval_status(status),
        limit=limit,
        offset=offset,
    )


async def list_audit_events(
    store: CoreStore,
    *,
    account_id: str | None,
    case_id: str | None = None,
    limit: int = 200,
) -> list[AuditEventResponse]:
    """Return ordered audit events visible to ``account_id``."""
    return await store.list_audit_events(account_id=account_id, case_id=case_id, limit=limit)


_AUDIT_VERIFY_BATCH_SIZE = 1000


async def verify_stored_audit_chain(
    store: CoreStore,
    *,
    batch_size: int = _AUDIT_VERIFY_BATCH_SIZE,
) -> AuditChainVerificationResponse:
    """Verify every per-account (and platform) SHA-256 hash chain stored in ``audit_events``."""
    after_seq = 0
    expected_prev_by_chain: dict[str, str] = {}
    expected_seq_by_chain: dict[str, int] = {}
    checked_total = 0

    async with store.read_only_snapshot():
        while True:
            events = await store.list_audit_events(
                account_id=None, after_seq=after_seq, limit=batch_size
            )
            if not events:
                break
            for event in events:
                chain_key = event.chain_key
                expected_seq = expected_seq_by_chain.get(chain_key, 1)
                if event.chain_seq > 0 and event.chain_seq != expected_seq:
                    return AuditChainVerificationResponse(
                        valid=False,
                        checked_count=checked_total + 1,
                        first_broken_id=event.id,
                    )
                expected_prev = expected_prev_by_chain.get(chain_key, GENESIS_HASH)
                item = AuditChainItem(
                    id=event.id,
                    actor_sub=event.actor_sub,
                    account_id=event.account_id,
                    module=event.module,
                    action=event.action,
                    resource_id=event.resource_id,
                    detail=event.detail,
                    created_at_iso=event.created_at.isoformat(),
                    prev_hash=event.prev_hash,
                    event_hash=event.event_hash,
                )
                valid, checked, broken_id = verify_audit_chain(
                    [item], initial_prev_hash=expected_prev
                )
                checked_total += checked
                if not valid:
                    return AuditChainVerificationResponse(
                        valid=False,
                        checked_count=checked_total,
                        first_broken_id=broken_id,
                    )
                expected_prev_by_chain[chain_key] = event.event_hash
                expected_seq_by_chain[chain_key] = expected_seq + 1
            after_seq = events[-1].seq
            if len(events) < batch_size:
                break

    return AuditChainVerificationResponse(
        valid=True,
        checked_count=checked_total,
        first_broken_id=None,
    )
