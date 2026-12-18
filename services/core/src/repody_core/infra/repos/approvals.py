"""Four-Eyes approvals and field overrides repository mixin."""

from collections import Counter
from datetime import UTC, datetime
from typing import Any, cast, get_args

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload, undefer

from repody_common.contracts import FourEyesApprovalEvent, FourEyesDecision
from repody_common.ids import new_id
from repody_core.domain.case_contents import HeadlineValue, correct_case_contents
from repody_core.domain.errors import ConflictError, FourEyesViolationError, NotFoundError
from repody_core.domain.hashing import canonical_sha256
from repody_core.infra.models import ApprovalTask, Case, FieldOverride
from repody_core.infra.repos.audit import AuditRepo
from repody_core.schemas.approvals import (
    ApprovalListResponse,
    ApprovalStatus,
    ApprovalTaskResponse,
    FieldOverrideInput,
)
from repody_core.schemas.cases import CaseStatus
from repody_rules import RuleResult


def _dumped(results: list[RuleResult] | None) -> list[dict[str, Any]] | None:
    return None if results is None else [result.model_dump(mode="json") for result in results]


def _rules_audited(results: list[dict[str, Any]] | None) -> dict[str, Any]:
    """How the rules stood, and the digest of their results: they cannot change unnoticed."""
    if not results:
        return {}
    return {
        "rule_counts": dict(Counter(result["status"] for result in results)),
        "rules_sha256": canonical_sha256({"rule_results": results}),
    }


class ApprovalsRepo:
    def __init__(self, session: AsyncSession, audit: AuditRepo) -> None:
        self._session = session
        self._audit = audit

    async def create_approval(
        self,
        *,
        approval_id: str,
        case_id: str,
        stage_name: str,
        payload_snapshot: dict[str, Any],
        payload_sha256: str,
        actor_sub: str,
        account_id: str | None,
        commit: bool = True,
    ) -> ApprovalTaskResponse:
        now = datetime.now(UTC)
        await self._session.execute(
            update(Case).where(Case.id == case_id).values(status="waiting_maker", updated_at=now)
        )
        stmt = (
            insert(ApprovalTask)
            .values(
                id=approval_id,
                case_id=case_id,
                stage_name=stage_name,
                status="waiting_maker",
                payload_snapshot=payload_snapshot,
                payload_sha256=payload_sha256,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_nothing(index_elements=[ApprovalTask.id])
            .returning(ApprovalTask)
            .options(selectinload(ApprovalTask.overrides))
        )
        task = await self._session.scalar(stmt)
        if task is None:
            raise ConflictError("Approval already exists.")
        await self._audit.append(
            actor_sub=actor_sub,
            account_id=account_id,
            module="core",
            action="approval.created",
            resource_id=approval_id,
            detail={"case_id": case_id, "payload_sha256": payload_sha256},
        )
        if commit:
            await self._session.commit()
        return ApprovalTaskResponse.model_validate(task)

    async def get_approval(self, approval_id: str) -> ApprovalTaskResponse | None:
        task = await self._session.scalar(
            select(ApprovalTask)
            .options(selectinload(ApprovalTask.overrides))
            .where(ApprovalTask.id == approval_id)
            .execution_options(populate_existing=True)
        )
        return ApprovalTaskResponse.model_validate(task) if task else None

    async def latest_case_approval(self, case_id: str) -> ApprovalTaskResponse | None:
        task = await self._session.scalar(
            select(ApprovalTask)
            .options(selectinload(ApprovalTask.overrides))
            .where(ApprovalTask.case_id == case_id)
            .order_by(ApprovalTask.created_at.desc(), ApprovalTask.id.desc())
            .limit(1)
        )
        return ApprovalTaskResponse.model_validate(task) if task else None

    async def list_approvals(
        self,
        *,
        account: str | None,
        status: ApprovalStatus | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> ApprovalListResponse:
        count_stmt = select(func.count(ApprovalTask.id))
        stmt = select(ApprovalTask)
        if account is not None:
            count_stmt = count_stmt.join(Case, Case.id == ApprovalTask.case_id).where(
                Case.account_id == account
            )
            stmt = stmt.join(Case, Case.id == ApprovalTask.case_id).where(
                Case.account_id == account
            )
        if status is not None:
            count_stmt = count_stmt.where(ApprovalTask.status == status)
            stmt = stmt.where(ApprovalTask.status == status)

        total = int((await self._session.scalar(count_stmt)) or 0)
        if total == 0:
            return ApprovalListResponse(items=[], total=0)

        tasks = await self._session.scalars(
            stmt.options(selectinload(ApprovalTask.overrides))
            .order_by(ApprovalTask.created_at.desc(), ApprovalTask.id.desc())
            .offset(offset)
            .limit(limit)
        )
        return ApprovalListResponse(
            items=[ApprovalTaskResponse.model_validate(task) for task in tasks], total=total
        )

    async def apply_maker_review(
        self,
        *,
        approval_id: str,
        expected_updated_at: datetime,
        maker_sub: str,
        next_status: ApprovalStatus,
        case_status: CaseStatus,
        updated_snapshot: dict[str, Any],
        payload_sha256: str,
        overrides: list[tuple[FieldOverrideInput, Any]],
        rule_results: list[RuleResult] | None,
        note: str,
        account_id: str | None,
    ) -> ApprovalTaskResponse:
        task = await self._lock_approval(approval_id, expected_updated_at)
        if task.status not in ("waiting_maker", "returned_to_maker"):
            raise ConflictError(
                "Approval is not ready for Maker review.", code="approval_not_ready"
            )
        case = await self._session.get(Case, task.case_id, options=[undefer(Case.extracted)])
        if case is None:
            raise NotFoundError(f"Case {task.case_id} was not found.")

        now = datetime.now(UTC)
        task.status = next_status
        task.payload_snapshot = updated_snapshot
        task.payload_sha256 = payload_sha256
        task.maker_sub = maker_sub
        task.maker_note = note
        task.maker_decided_at = now
        task.rule_results = _dumped(rule_results)
        task.checker_sub = None
        task.checker_note = ""
        task.checker_decided_at = None
        task.updated_at = now
        case.status = case_status
        case.updated_at = now

        for item, before_val in overrides:
            self._session.add(
                FieldOverride(
                    id=new_id("ov"),
                    case_id=task.case_id,
                    approval_task_id=task.id,
                    field_path=item.field_path,
                    before_value=before_val,
                    after_value=item.after_value,
                    actor_sub=maker_sub,
                    reason=item.reason,
                    created_at=now,
                )
            )

        await self._audit.append(
            actor_sub=maker_sub,
            account_id=account_id,
            module="core",
            action="approval.maker_submitted",
            resource_id=task.id,
            detail={
                "case_id": task.case_id,
                "override_count": len(overrides),
                "payload_sha256": payload_sha256,
                **_rules_audited(task.rule_results),
            },
        )
        await self._session.commit()
        await self._session.refresh(task, ["overrides"])
        return ApprovalTaskResponse.model_validate(task)

    async def apply_checker_decision(
        self,
        *,
        approval_id: str,
        expected_updated_at: datetime,
        checker_sub: str,
        decision: FourEyesDecision,
        next_status: ApprovalStatus,
        case_status: CaseStatus,
        note: str,
        account_id: str | None,
    ) -> ApprovalTaskResponse:
        task = await self._lock_approval(approval_id, expected_updated_at)
        if task.status != "waiting_checker" or task.maker_sub is None:
            raise ConflictError(
                "Approval is not ready for Checker review.", code="approval_not_ready"
            )
        if task.maker_sub == checker_sub:
            raise FourEyesViolationError()
        case = await self._session.get(Case, task.case_id, options=[undefer(Case.extracted)])
        if case is None:
            raise NotFoundError(f"Case {task.case_id} was not found.")

        now = datetime.now(UTC)
        task.status = next_status
        task.checker_sub = checker_sub
        task.checker_note = note
        task.checker_decided_at = now
        task.decision_event_pushed_at = None
        task.updated_at = now
        case.status = case_status
        case.updated_at = now
        if decision == "approved":
            extracted = task.payload_snapshot.get("extracted_data")
            has_overrides = (
                await self._session.scalar(
                    select(FieldOverride.id)
                    .where(FieldOverride.approval_task_id == task.id)
                    .limit(1)
                )
                is not None
            )
            if has_overrides and isinstance(extracted, dict):
                contents = correct_case_contents(
                    [HeadlineValue.model_validate(item) for item in case.headline],
                    case.extracted,
                    cast(dict[str, Any], extracted),
                )
                case.extracted = contents.extracted
                case.headline = [item.model_dump() for item in contents.headline]
                case.search_text = contents.search_text
                case.document_keys = contents.document_keys

        await self._audit.append(
            actor_sub=checker_sub,
            account_id=account_id,
            module="core",
            action="approval.checker_decided",
            resource_id=task.id,
            detail={
                "case_id": task.case_id,
                "decision": decision,
                "payload_sha256": task.payload_sha256,
                **_rules_audited(task.rule_results),
            },
        )
        try:
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            if "four_eyes_distinct_actors" in str(exc):
                raise FourEyesViolationError() from exc
            raise ConflictError("Approval decision conflicted with existing state.") from exc
        await self._session.refresh(task, ["overrides"])
        return ApprovalTaskResponse.model_validate(task)

    async def _lock_approval(self, approval_id: str, expected_updated_at: datetime) -> ApprovalTask:
        task = await self._session.scalar(
            select(ApprovalTask)
            .where(ApprovalTask.id == approval_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if task is None:
            raise NotFoundError(f"Approval {approval_id} was not found.")
        if task.updated_at != expected_updated_at:
            raise ConflictError(
                "Approval changed during review. Reload it before trying again.",
                code="approval_changed",
            )
        return task

    async def pending_decision_events(self, limit: int) -> list[FourEyesApprovalEvent]:
        tasks = await self._session.scalars(
            select(ApprovalTask)
            .where(
                ApprovalTask.checker_decided_at.is_not(None),
                ApprovalTask.decision_event_pushed_at.is_(None),
                # Cancellation supersedes a pending return-to-maker event, but retains its audit data.
                ApprovalTask.status.in_(get_args(FourEyesDecision)),
            )
            .order_by(ApprovalTask.checker_decided_at)
            .limit(limit)
        )
        # A decided task has both actors, its decision as status, and its decision time.
        return [
            FourEyesApprovalEvent.model_validate(
                {
                    "approval_id": task.id,
                    "case_id": task.case_id,
                    "payload_sha256": task.payload_sha256,
                    "maker_sub": task.maker_sub,
                    "checker_sub": task.checker_sub,
                    "decision": task.status,
                    "note": task.checker_note,
                    "decided_at": task.checker_decided_at,
                }
            )
            for task in tasks
        ]

    async def mark_decision_event_pushed(self, approval_id: str, decided_at: datetime) -> None:
        # Only that decision: a later one (after a return to the maker) still needs its push.
        await self._session.execute(
            update(ApprovalTask)
            .where(
                ApprovalTask.id == approval_id,
                ApprovalTask.checker_decided_at == decided_at,
            )
            .values(decision_event_pushed_at=datetime.now(UTC))
        )
        await self._session.commit()
