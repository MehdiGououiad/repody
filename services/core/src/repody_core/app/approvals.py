"""Four-Eyes (Maker-Checker) approval use cases and audit verification."""

import json
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

import structlog

from repody_common.contracts import FourEyesApprovalEvent, FourEyesDecision
from repody_common.ids import new_id
from repody_core.app.corrections import read_correction, recheck, reviewed_stage
from repody_core.app.ports import ApprovalCheckpointStore, CoreStore, EventPublisher
from repody_core.domain.errors import (
    ConflictError,
    DecisionNoteRequiredError,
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
from repody_core.domain.lifecycle import (
    REVIEW_EVIDENCE_FIELDS,
    approval_is_intact,
    assert_approval_transition,
)
from repody_core.schemas.approvals import (
    ApprovalListResponse,
    ApprovalStatus,
    ApprovalTaskResponse,
    CheckerDecisionRequest,
    CreateApprovalRequest,
    FieldOverrideInput,
    MakerSubmitRequest,
    ReviewPreview,
)
from repody_core.schemas.audit import AuditChainVerificationResponse, AuditEventResponse
from repody_core.schemas.cases import MAX_INPUT_PAYLOAD_BYTES, CaseResponse, CaseStatus
from repody_core.schemas.pipelines import (
    PipelineApprovalRequest,
    PipelineApprovalState,
    review_checkpoint,
)
from repody_rules import RuleResult

log = structlog.get_logger(__name__)

_CASE_STATUS_AFTER: dict[FourEyesDecision, CaseStatus] = {
    "approved": "approved",
    "rejected": "rejected",
    "returned_to_maker": "waiting_maker",
}


def apply_field_override(target: dict[str, Any], field_path: str, after_value: Any) -> Any:
    """Set ``field_path`` in ``target`` (in place) and return a copy of the value it replaced.

    The path is dot-separated (``invoice.total``, ``line_items.0.amount``): a segment names a key
    of an object or, when the parent is a list, an index into it. Extraction stores a grouped
    field under one dotted key (``seller.id``), so a key may span several segments. Every parent
    must already exist, so a correction never rebuilds the extracted data; the last key of an
    object may be new (a field the extraction missed).
    """
    parts = field_path.split(".")
    if parts[0] in REVIEW_EVIDENCE_FIELDS:
        raise InvalidInputError("Review evidence references cannot be changed.")
    if not field_path or any(not part for part in parts):
        raise InvalidInputError(f"Override path {field_path!r} has an empty segment.")

    cursor: Any = target
    depth = 0
    while True:
        where = ".".join(parts[: depth + 1])
        if isinstance(cursor, list):
            items = cast(list[Any], cursor)
            segment = parts[depth]
            if not (segment.isascii() and segment.isdecimal()) or int(segment) >= len(items):
                raise InvalidInputError(f"Override path {where!r} is not an item of the list.")
            index = int(segment)
            depth += 1
            if depth == len(parts):
                before_value = deepcopy(items[index])
                items[index] = deepcopy(after_value)
                return before_value
            cursor = items[index]
        elif isinstance(cursor, dict):
            fields = cast(dict[str, Any], cursor)
            key, width = _object_key(fields, parts[depth:], where)
            depth += width
            if depth == len(parts):
                before_value = deepcopy(fields.get(key))
                fields[key] = deepcopy(after_value)
                return before_value
            cursor = fields[key]
        else:
            raise InvalidInputError(f"Override path {where!r} goes inside a single value.")


def _object_key(fields: dict[str, Any], rest: list[str], where: str) -> tuple[str, int]:
    """The key of ``fields`` that ``rest`` starts with, and how many segments it spans."""
    for width in range(1, len(rest) + 1):
        key = ".".join(rest[:width])
        if key in fields:
            return key, width
    if len(rest) == 1:
        return rest[0], 1
    raise InvalidInputError(f"Override path {where!r} does not exist.")


async def resolve_pipeline_approval(
    store: ApprovalCheckpointStore, request: PipelineApprovalRequest
) -> PipelineApprovalState:
    """Open a checkpoint on first delivery and verify the persisted decision on every read."""
    if request.initial_payload is not None:
        approval = await store.open_pipeline_approval(
            request, payload_sha256=canonical_sha256(request.initial_payload)
        )
    else:
        approval = await store.get_approval(request.approval_id)
    if (
        approval is None
        or approval.status == "cancelled"
        or approval.case_id != request.case_id
        or (request.stage_name is not None and approval.stage_name != request.stage_name)
    ):
        return PipelineApprovalState(status="invalid")
    if approval.status == "approved" and not approval_is_intact(
        maker_sub=approval.maker_sub,
        checker_sub=approval.checker_sub,
        payload=approval.payload_snapshot,
        digest=approval.payload_sha256,
    ):
        return PipelineApprovalState(status="invalid")
    return PipelineApprovalState(
        status=approval.status,
        linked=request.initial_payload is not None,
        payload_snapshot=approval.payload_snapshot if approval.status == "approved" else None,
        checker_decided_at=approval.checker_decided_at,
    )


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


async def _load(
    store: CoreStore, approval_id: str, account_id: str | None
) -> tuple[ApprovalTaskResponse, CaseResponse]:
    """The approval and its case, if the case is visible to ``account_id``."""
    task = await store.get_approval(approval_id)
    case = await store.get_case(task.case_id, account=account_id) if task else None
    if task is None or case is None:
        raise NotFoundError(f"Approval {approval_id} was not found.")
    return task, case


async def get_approval(
    store: CoreStore,
    *,
    approval_id: str,
    account_id: str | None,
) -> ApprovalTaskResponse:
    """Fetch an approval task scoped to the caller's account."""
    task, _case = await _load(store, approval_id, account_id)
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
    task, case = await _load(store, approval_id, account_id)
    review = await _corrected(store, task, case, request.overrides)
    return await store.apply_maker_review(
        approval_id=task.id,
        expected_updated_at=task.updated_at,
        maker_sub=maker_sub,
        next_status="waiting_checker",
        case_status="waiting_checker",
        updated_snapshot=review.snapshot,
        payload_sha256=canonical_sha256(review.snapshot),
        overrides=review.overrides,
        rule_results=review.rule_results,
        note=request.note,
        account_id=case.account_id,
    )


async def preview_maker_review(
    store: CoreStore, *, approval_id: str, account_id: str | None, request: MakerSubmitRequest
) -> ReviewPreview:
    """Check the corrections and run the rules on them, changing nothing."""
    task, case = await _load(store, approval_id, account_id)
    review = await _corrected(store, task, case, request.overrides)
    return ReviewPreview(rule_results=review.rule_results or [])


@dataclass(frozen=True, slots=True)
class _Review:
    snapshot: dict[str, Any]
    overrides: list[tuple[FieldOverrideInput, Any]]  # with the value each one replaced
    rule_results: list[RuleResult] | None


async def _corrected(
    store: CoreStore,
    task: ApprovalTaskResponse,
    case: CaseResponse,
    corrections: list[FieldOverrideInput],
) -> _Review:
    """The values under review with the corrections, and what the workflow's rules say of them."""
    try:
        assert_approval_transition(task.status, "waiting_checker")
    except ValueError as exc:
        raise ConflictError(str(exc)) from exc

    stage = None
    if checkpoint := review_checkpoint(task.id):
        pipeline_id, position = checkpoint
        stage = reviewed_stage(
            await store.get_pipeline_run(pipeline_id, account=case.account_id), position
        )
    snapshot = deepcopy(task.payload_snapshot)
    overrides: list[tuple[FieldOverrideInput, Any]] = []
    for item in corrections:
        if stage is not None:
            value = read_correction(stage, item.field_path, item.after_value)
            item = item.model_copy(update={"after_value": value})
        overrides.append((item, apply_field_override(snapshot, item.field_path, item.after_value)))
    if len(json.dumps(snapshot, default=str).encode()) > MAX_INPUT_PAYLOAD_BYTES:
        raise InvalidInputError("Approval payload snapshot exceeds the 256 KiB limit.")
    return _Review(
        snapshot=snapshot,
        overrides=overrides,
        rule_results=recheck(stage, snapshot, received_at=case.created_at) if stage else None,
    )


def _needs_note(task: ApprovalTaskResponse, decision: FourEyesDecision) -> bool:
    return decision != "approved" or any(
        rule.status in ("failed", "error") for rule in task.rule_results or []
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
    task, case = await _load(store, approval_id, account_id)
    if task.status != "waiting_checker" or task.maker_sub is None:
        raise ConflictError("Approval is not ready for Checker review.", code="approval_not_ready")
    if request.expected_updated_at is not None and request.expected_updated_at != task.updated_at:
        raise ConflictError(
            "Approval changed during review. Reload it before trying again.",
            code="approval_changed",
        )
    if checker_sub == task.maker_sub:
        raise FourEyesViolationError()
    if not request.note.strip() and _needs_note(task, request.decision):
        raise DecisionNoteRequiredError()

    try:
        assert_approval_transition(task.status, request.decision)
    except ValueError as exc:
        raise ConflictError(str(exc)) from exc

    updated = await store.apply_checker_decision(
        approval_id=task.id,
        expected_updated_at=task.updated_at,
        checker_sub=checker_sub,
        decision=request.decision,
        next_status=request.decision,
        case_status=_CASE_STATUS_AFTER[request.decision],
        note=request.note,
        account_id=case.account_id,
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
    except Exception:  # the decision is committed; the upkeep cron pushes its event
        log.warning("approval_notification_failed", approval_id=updated.id, exc_info=True)
    return updated


async def list_approvals(
    store: CoreStore,
    *,
    account_id: str | None,
    status: ApprovalStatus | None = None,
    limit: int = 25,
    offset: int = 0,
) -> ApprovalListResponse:
    """List Four-Eyes approval tasks visible to ``account_id`` ordered newest first."""
    return await store.list_approvals(
        account=account_id,
        status=status,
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
