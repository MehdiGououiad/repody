"""Four-Eyes approvals and field overrides repository mixin."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.contracts import FourEyesApprovalEvent, FourEyesDecision
from repody_common.ids import new_id
from repody_core.infra.models import ApprovalTask, Case, FieldOverride
from repody_core.infra.repos.audit import AuditRepo
from repody_core.schemas.approvals import (
    ApprovalListResponse,
    ApprovalStatus,
    ApprovalTaskResponse,
    FieldOverrideInput,
    FieldOverrideResponse,
)
from repody_core.schemas.cases import CaseStatus
from repody_core.schemas.errors import ConflictError, FourEyesViolationError, NotFoundError


def approval_to_schema(
    task: ApprovalTask,
    overrides: list[FieldOverride],
) -> ApprovalTaskResponse:
    return ApprovalTaskResponse(
        id=task.id,
        case_id=task.case_id,
        stage_name=task.stage_name,
        status=task.status,
        payload_snapshot=task.payload_snapshot,
        payload_sha256=task.payload_sha256,
        maker_sub=task.maker_sub,
        maker_note=task.maker_note,
        maker_decided_at=task.maker_decided_at,
        checker_sub=task.checker_sub,
        checker_note=task.checker_note,
        checker_decided_at=task.checker_decided_at,
        created_at=task.created_at,
        updated_at=task.updated_at,
        overrides=[
            FieldOverrideResponse(
                id=ov.id,
                case_id=ov.case_id,
                approval_task_id=ov.approval_task_id,
                field_path=ov.field_path,
                before_value=ov.before_value,
                after_value=ov.after_value,
                actor_sub=ov.actor_sub,
                reason=ov.reason,
                created_at=ov.created_at,
            )
            for ov in overrides
        ],
    )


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
    ) -> ApprovalTaskResponse:
        now = datetime.now(UTC)
        task = ApprovalTask(
            id=approval_id,
            case_id=case_id,
            stage_name=stage_name,
            status="waiting_maker",
            payload_snapshot=payload_snapshot,
            payload_sha256=payload_sha256,
            created_at=now,
            updated_at=now,
        )
        self._session.add(task)
        await self._audit.append(
            actor_sub=actor_sub,
            account_id=account_id,
            module="core",
            action="approval.created",
            resource_id=approval_id,
            detail={"case_id": case_id, "payload_sha256": payload_sha256},
        )
        await self._session.commit()
        return approval_to_schema(task, [])

    async def get_approval(self, approval_id: str) -> ApprovalTaskResponse | None:
        task = await self._session.get(ApprovalTask, approval_id)
        if task is None:
            return None
        overrides = list(
            await self._session.scalars(
                select(FieldOverride)
                .where(FieldOverride.approval_task_id == approval_id)
                .order_by(FieldOverride.created_at.asc())
            )
        )
        return approval_to_schema(task, overrides)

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

        tasks = list(
            await self._session.scalars(
                stmt.order_by(ApprovalTask.created_at.desc(), ApprovalTask.id.desc())
                .offset(offset)
                .limit(limit)
            )
        )
        if not tasks:
            return ApprovalListResponse(items=[], total=total)

        task_ids = [task.id for task in tasks]
        override_rows = list(
            await self._session.scalars(
                select(FieldOverride)
                .where(FieldOverride.approval_task_id.in_(task_ids))
                .order_by(FieldOverride.created_at.asc(), FieldOverride.id.asc())
            )
        )
        overrides_by_task: dict[str, list[FieldOverride]] = {}
        for ov in override_rows:
            overrides_by_task.setdefault(ov.approval_task_id, []).append(ov)

        return ApprovalListResponse(
            items=[approval_to_schema(task, overrides_by_task.get(task.id, [])) for task in tasks],
            total=total,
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
        note: str,
        account_id: str | None,
    ) -> ApprovalTaskResponse:
        task = await self._lock_approval(approval_id, expected_updated_at)
        if task.status not in ("waiting_maker", "returned_to_maker"):
            raise ConflictError("Approval is not ready for Maker review.")
        case = await self._session.get(Case, task.case_id)
        if case is None:
            raise NotFoundError(f"Case {task.case_id} was not found.")

        now = datetime.now(UTC)
        task.status = next_status
        task.payload_snapshot = updated_snapshot
        task.payload_sha256 = payload_sha256
        task.maker_sub = maker_sub
        task.maker_note = note
        task.maker_decided_at = now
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
            },
        )
        await self._session.commit()
        return await self.get_approval(approval_id)  # type: ignore[return-value]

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
            raise ConflictError("Approval is not ready for Checker review.")
        if task.maker_sub == checker_sub:
            raise FourEyesViolationError()
        case = await self._session.get(Case, task.case_id)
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
            },
        )
        try:
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            if "four_eyes_distinct_actors" in str(exc):
                raise FourEyesViolationError() from exc
            raise ConflictError("Approval decision conflicted with existing state.") from exc
        return await self.get_approval(approval_id)  # type: ignore[return-value]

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
            raise ConflictError("Approval changed during review. Reload it before trying again.")
        return task

    async def pending_decision_events(self, limit: int) -> list[FourEyesApprovalEvent]:
        tasks = await self._session.scalars(
            select(ApprovalTask)
            .where(
                ApprovalTask.checker_decided_at.is_not(None),
                ApprovalTask.decision_event_pushed_at.is_(None),
            )
            .order_by(ApprovalTask.checker_decided_at)
            .limit(limit)
        )
        return [
            FourEyesApprovalEvent(
                approval_id=task.id,
                case_id=task.case_id,
                payload_sha256=task.payload_sha256,
                maker_sub=task.maker_sub or "",
                checker_sub=task.checker_sub or "",
                decision=task.status,  # type: ignore[arg-type]  # decided statuses only
                note=task.checker_note,
                decided_at=task.checker_decided_at or datetime.now(UTC),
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
