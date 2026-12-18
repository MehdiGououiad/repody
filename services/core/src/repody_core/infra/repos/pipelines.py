"""Pipelines, stage result persistence, and reconciliation repository."""

from datetime import UTC, datetime, timedelta
from math import ceil
from typing import Any, NamedTuple

import structlog
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, selectinload, undefer

from repody_common.ids import new_id
from repody_core.domain.errors import (
    CommitUnconfirmedError,
    ConflictError,
    CoreError,
    DuplicatePipelineSubmissionError,
    ForbiddenError,
    FraudRateLimitError,
    NotFoundError,
)
from repody_core.domain.lifecycle import OPEN_APPROVAL_STATES
from repody_core.domain.submission import SubmissionIdentity
from repody_core.infra.models import (
    ApprovalTask,
    Artifact,
    Case,
    CreditReservation,
    PipelineRun,
    PipelineStageResult,
)
from repody_core.infra.repos.approvals import ApprovalsRepo
from repody_core.infra.repos.audit import AuditRepo
from repody_core.infra.repos.credits import CreditsRepo
from repody_core.infra.repos.fraud_reads import FRAUD_STAGE_KINDS as _FRAUD_STAGE_KINDS
from repody_core.schemas.approvals import ApprovalTaskResponse
from repody_core.schemas.cases import CaseStatus, PipelineStatus, RunErrorCode
from repody_core.schemas.pipelines import (
    FinalizeIdpStageInput,
    FinalizeIdpStageOutput,
    PipelineApprovalRequest,
    PipelineKind,
    PipelineRunResponse,
    PipelineStageRecord,
    PipelineTaskInput,
    SplitChildPlan,
    StageResultResponse,
)

log = structlog.get_logger(__name__)
_TERMINAL_PIPELINE_STATUSES = frozenset({"done", "rejected", "failed", "cancelled"})
_TERMINAL_STATE_ERROR = "Pipeline already reached a terminal state."


class RunCheck(NamedTuple):
    pipeline_id: str
    account_id: str | None
    run_id: str
    cancel: bool


def _set_active_stage(run: PipelineRun, index: int | None, now: datetime) -> None:
    """Record the active stage cursor on ``PipelineRun`` without extra Hatchet steps."""
    if index is not None and 0 <= index < len(run.stages):
        kind = run.stages[index].get("kind")
        run.current_stage_index = index
        run.current_stage_kind = kind if isinstance(kind, str) else None
        run.stage_started_at = now
        return
    run.current_stage_index = None
    run.current_stage_kind = None
    run.stage_started_at = None


def _bind_run(run: PipelineRun, run_id: str) -> None:
    run.hatchet_run_id = run_id
    run.dispatch_input = None
    if run.hatchet_check_at is None:
        run.hatchet_check_at = datetime.now(UTC) + timedelta(minutes=2)


def _request_cancellation(run: PipelineRun, run_id: str) -> None:
    pending = run.pending_cancellations or []
    if run_id not in pending:
        run.pending_cancellations = [*pending, run_id]
        run.hatchet_check_at = datetime.now(UTC)


class PipelinesRepo:
    def __init__(
        self,
        session: AsyncSession,
        audit: AuditRepo,
        credits: CreditsRepo,
        approvals: ApprovalsRepo,
    ) -> None:
        self._session = session
        self._audit = audit
        self._credits = credits
        self._approvals = approvals

    async def _admit_run(
        self, pipeline_id: str, account: str, fraud_limit: int, holds: dict[int, int] | None
    ) -> None:
        # Reuse the credit admission key for runs that need both checks.
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"repody_core_credit_admission:{account}"},
        )
        # A separate statement sees the previous holder's commit under READ COMMITTED.
        if fraud_limit:
            delay = await self.fraud_retry_after(
                account=account, limit=fraud_limit, exclude_id=pipeline_id
            )
            if delay is not None:
                raise FraudRateLimitError(delay)
        if holds:
            await self._credits.reserve_credits(pipeline_id, account, holds)

    async def _assert_case_can_start_pipeline(
        self, case_id: str, pipeline_id: str, stages: list[dict[str, Any]]
    ) -> Case:
        """Lock ``case_id`` and enforce single-active-run, Four-Eyes, and workflow invariants."""
        case = await self._session.get(Case, case_id, with_for_update=True, populate_existing=True)
        if case is None:
            raise NotFoundError(f"Case {case_id} was not found.")
        active_run_id = await self._session.scalar(
            select(PipelineRun.id)
            .where(
                PipelineRun.case_id == case_id,
                PipelineRun.finished_at.is_(None),
                PipelineRun.id != pipeline_id,
            )
            .limit(1)
        )
        if active_run_id is not None:
            raise ConflictError("This case already has a run in progress.", code="run_in_progress")
        latest_approval_status = await self._session.scalar(
            select(ApprovalTask.status)
            .where(ApprovalTask.case_id == case_id)
            .order_by(ApprovalTask.created_at.desc(), ApprovalTask.id.desc())
            .limit(1)
        )
        if case.status in ("approved", "waiting_maker", "waiting_checker") or (
            latest_approval_status is not None
            and latest_approval_status
            in ("waiting_maker", "waiting_checker", "returned_to_maker", "approved", "rejected")
        ):
            raise ConflictError(
                "A person is reviewing or has decided this case. Start a new one.",
                code="case_decided",
            )
        has_prior_workflow = await self._session.scalar(
            select(PipelineRun.id)
            .where(
                PipelineRun.case_id == case_id,
                PipelineRun.id != pipeline_id,
                PipelineRun.stages.contains([{"kind": "published_idp_workflow"}]),
            )
            .limit(1)
        )
        if has_prior_workflow is not None and not any(
            s.get("kind") == "published_idp_workflow" for s in stages
        ):
            raise ConflictError("A workflow case must be run with a published workflow.")
        return case

    async def create_pipeline_run(
        self,
        *,
        pipeline_id: str,
        case_id: str,
        stages: list[dict[str, Any]],
        actor_sub: str,
        account_id: str | None,
        dispatch_input: PipelineTaskInput,
        kind: PipelineKind = "pipeline",
        submission: SubmissionIdentity | None = None,
        fraud_hourly_limit: int = 0,
        credit_holds: dict[int, int] | None = None,
        record_case_created_audit: bool = False,
        case_artifact_count: int = 0,
    ) -> PipelineRunResponse:
        now = datetime.now(UTC)
        run = PipelineRun(
            id=pipeline_id,
            case_id=case_id,
            account_id=account_id,
            kind=kind,
            idempotency_key=submission.key if submission else None,
            request_sha256=submission.request_sha256 if submission else None,
            stages=stages,
            status="queued",
            current_stage_index=None,
            current_stage_kind=None,
            stage_started_at=None,
            hatchet_run_id=None,
            error=None,
            latest_approval_id=None,
            dispatch_input=dispatch_input.model_dump(mode="json"),
            created_at=now,
            finished_at=None,
            stage_results=[],
        )
        # Resolve duplicate keys first. Lock order is rows, account admission, audit chain.
        self._session.add(run)
        try:
            await self._session.flush()
            case = await self._assert_case_can_start_pipeline(case_id, pipeline_id, stages)
            # The case follows its new run, from the queue on.
            if case.status in ("open", "completed", "failed", "rejected"):
                case.status = "in_progress"
                case.updated_at = now
                await self._session.flush()
            if account_id is not None and (fraud_hourly_limit or credit_holds):
                await self._admit_run(pipeline_id, account_id, fraud_hourly_limit, credit_holds)
            if record_case_created_audit:
                await self._audit.append(
                    actor_sub=actor_sub,
                    account_id=account_id,
                    module="core",
                    action="case.created",
                    resource_id=case_id,
                    detail={"artifact_count": case_artifact_count},
                )
            await self._audit.append(
                actor_sub=actor_sub,
                account_id=account_id,
                module="core",
                action="pipeline.started",
                resource_id=pipeline_id,
                detail={"case_id": case_id, "kind": kind, "stage_count": len(stages)},
            )
            await self._session.flush()
            response = PipelineRunResponse.model_validate(run)
        except IntegrityError:
            await self._session.rollback()
            if submission is not None:
                existing = await self.find_pipeline_by_idempotency_key(
                    kind=kind, account=account_id, submission=submission
                )
                if existing is not None:
                    raise DuplicatePipelineSubmissionError(existing) from None
            raise
        except Exception:
            await self._session.rollback()
            raise
        try:
            await self._session.commit()
        except Exception as exc:
            raise CommitUnconfirmedError from exc
        return response

    async def find_pipeline_by_idempotency_key(
        self,
        *,
        kind: PipelineKind,
        account: str | None,
        submission: SubmissionIdentity,
    ) -> PipelineRunResponse | None:
        stmt = (
            select(PipelineRun)
            .options(selectinload(PipelineRun.stage_results))
            .where(
                PipelineRun.kind == kind,
                PipelineRun.idempotency_key == submission.key,
                PipelineRun.account_id == account
                if account is not None
                else PipelineRun.account_id.is_(None),
            )
            .limit(1)
        )
        run = await self._session.scalar(stmt)
        if run is None:
            return None
        submission.verify_retry(run.request_sha256)
        return PipelineRunResponse.model_validate(run)

    async def pending_pipeline_dispatches(self, limit: int) -> list[tuple[str, dict[str, Any]]]:
        """Prioritize fewer attempts, then age. Validate each raw input in the worker."""
        rows = await self._session.execute(
            select(PipelineRun.id, PipelineRun.dispatch_input, PipelineRun.created_at)
            .where(
                PipelineRun.hatchet_run_id.is_(None),
                PipelineRun.dispatch_input.is_not(None),
                PipelineRun.status == "queued",
            )
            .order_by(PipelineRun.dispatch_attempts, PipelineRun.created_at)
            .limit(limit)
        )
        batch = rows.all()
        if batch:
            oldest = min(row.created_at for row in batch)
            log.info(
                "pipeline_recovery_batch",
                count=len(batch),
                oldest_seconds=(datetime.now(UTC) - oldest).total_seconds(),
            )
        return [(row.id, row.dispatch_input) for row in batch if row.dispatch_input is not None]

    async def record_dispatch_failure(self, pipeline_id: str, *, max_attempts: int) -> int:
        """Count a failed dispatch; at ``max_attempts`` the run fails. Returns the attempts."""
        run = await self._session.get(
            PipelineRun, pipeline_id, with_for_update=True, populate_existing=True
        )
        if run is None or run.status != "queued" or run.hatchet_run_id is not None:
            await self._session.commit()
            return 0
        run.dispatch_attempts += 1
        attempts = run.dispatch_attempts
        if attempts >= max_attempts:
            await self._update_pipeline_status(
                run,
                "failed",
                error="The pipeline could not be started.",
                error_code="service_unavailable",
            )
        await self._session.commit()
        return attempts

    async def set_pipeline_hatchet_run(
        self,
        *,
        pipeline_id: str,
        hatchet_run_id: str,
    ) -> PipelineRunResponse:
        run = await self._session.scalar(
            select(PipelineRun)
            .options(selectinload(PipelineRun.stage_results))
            .where(PipelineRun.id == pipeline_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if run is None:
            raise NotFoundError(f"Pipeline {pipeline_id} was not found.")
        if run.status not in ("failed", "cancelled") and run.hatchet_run_id is None:
            _bind_run(run, hatchet_run_id)
        if run.status == "cancelled" or run.hatchet_run_id != hatchet_run_id:
            _request_cancellation(run, hatchet_run_id)
        await self._session.commit()
        return PipelineRunResponse.model_validate(run)

    async def claim_run_checks(self, limit: int) -> list[RunCheck]:
        """Reserve separate capacity for cancellations and owners. Release locks before RPCs."""
        now = datetime.now(UTC)
        due = (
            select(PipelineRun)
            .options(
                load_only(
                    PipelineRun.account_id,
                    PipelineRun.pending_cancellations,
                    PipelineRun.hatchet_run_id,
                    PipelineRun.finished_at,
                )
            )
            .where(or_(PipelineRun.hatchet_check_at.is_(None), PipelineRun.hatchet_check_at <= now))
            .order_by(PipelineRun.hatchet_check_at.asc().nulls_first(), PipelineRun.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        cancellations = await self._session.scalars(
            due.where(PipelineRun.pending_cancellations.is_not(None))
        )
        owners = await self._session.scalars(
            due.where(
                PipelineRun.pending_cancellations.is_(None),
                PipelineRun.hatchet_run_id.is_not(None),
                PipelineRun.finished_at.is_(None),
            )
        )
        checks: list[RunCheck] = []
        for run in [*cancellations, *owners]:
            pending = run.pending_cancellations
            if pending:
                checks.append(RunCheck(run.id, run.account_id, pending[0], True))
                # A missing duplicate must not block later cancellation targets.
                run.pending_cancellations = pending[1:] + pending[:1]
            if run.finished_at is None and run.hatchet_run_id:
                checks.append(RunCheck(run.id, run.account_id, run.hatchet_run_id, False))
            run.hatchet_check_at = now + timedelta(seconds=45 if pending else 240)
        await self._session.commit()
        return checks

    async def confirm_cancellation(self, pipeline_id: str, run_id: str) -> None:
        """Forget only the confirmed target, preserving concurrent late acknowledgements."""
        run = await self._session.get(
            PipelineRun, pipeline_id, with_for_update=True, populate_existing=True
        )
        if run and run.pending_cancellations:
            run.pending_cancellations = [
                key for key in run.pending_cancellations if key != run_id
            ] or None
        await self._session.commit()

    async def open_pipeline_approval(
        self, request: PipelineApprovalRequest, *, payload_sha256: str
    ) -> ApprovalTaskResponse | None:
        """Serialize opening with cancellation. Never reattach a stale checkpoint on replay."""
        pipeline_id = request.checkpoint_pipeline_id
        if not pipeline_id or not request.stage_name or request.initial_payload is None:
            return None
        run = await self._session.get(
            PipelineRun, pipeline_id, with_for_update=True, populate_existing=True
        )
        if (
            run is None
            or run.case_id != request.case_id
            or run.account_id != request.account_id
            or run.finished_at is not None
        ):
            return None
        if run.status == "waiting_approval" and run.latest_approval_id == request.approval_id:
            return await self._approvals.get_approval(request.approval_id)
        if run.status != "running":
            return None
        approval = await self._approvals.get_approval(request.approval_id)
        if approval is not None:
            return None
        approval = await self._approvals.create_approval(
            approval_id=request.approval_id,
            case_id=run.case_id,
            stage_name=request.stage_name,
            payload_snapshot=request.initial_payload,
            payload_sha256=payload_sha256,
            actor_sub="system:pipeline",
            account_id=run.account_id,
            commit=False,
        )
        await self._update_pipeline_status(run, "waiting_approval", latest_approval_id=approval.id)
        await self._session.commit()
        return approval

    async def set_pipeline_status(
        self,
        pipeline_id: str,
        status: PipelineStatus,
        *,
        hatchet_run_id: str | None = None,
        error: str | None = None,
        error_code: RunErrorCode | None = None,
        latest_approval_id: str | None = None,
    ) -> None:
        run = await self._session.get(
            PipelineRun, pipeline_id, with_for_update=True, populate_existing=True
        )
        if run is None:
            raise NotFoundError(f"Pipeline {pipeline_id} was not found.")
        if run.finished_at is not None:
            if run.status == status:
                await self._session.commit()
                return
            raise ConflictError(_TERMINAL_STATE_ERROR)
        if hatchet_run_id:
            if run.hatchet_run_id not in (None, hatchet_run_id):
                raise ConflictError("Another Hatchet run owns this pipeline.")
            _bind_run(run, hatchet_run_id)
        await self._update_pipeline_status(
            run,
            status,
            error=error,
            error_code=error_code,
            latest_approval_id=latest_approval_id,
        )
        await self._session.commit()

    async def _update_pipeline_status(
        self,
        run: PipelineRun,
        status: PipelineStatus,
        *,
        error: str | None = None,
        error_code: RunErrorCode | None = None,
        latest_approval_id: str | None = None,
    ) -> None:
        now = datetime.now(UTC)
        run.status = status
        if error is not None:
            run.error = error
            run.error_code = error_code or "failed"
        if latest_approval_id is not None:
            run.latest_approval_id = latest_approval_id
        if status == "running":
            max_done = await self._session.scalar(
                select(func.max(PipelineStageResult.stage_index)).where(
                    PipelineStageResult.pipeline_run_id == run.id
                )
            )
            next_index = 0 if max_done is None else max_done + 1
            _set_active_stage(run, next_index if next_index < len(run.stages) else None, now)
        elif status == "waiting_approval":
            run.current_stage_kind = "four_eyes_gate"
            run.stage_started_at = now
        elif status in _TERMINAL_PIPELINE_STATUSES:
            _set_active_stage(run, None, now)
        # Update parent Case before acquiring approval/audit locks so lock order stays
        # Case -> ApprovalTask -> audit_chain (matching ApprovalsRepo and preventing AB-BA deadlocks).
        parent_case = await self._session.get(Case, run.case_id)
        if parent_case is not None:
            next_case_status: CaseStatus | None = None
            if status == "waiting_approval" and parent_case.status == "in_progress":
                next_case_status = "waiting_maker"
            elif status == "done" and parent_case.status == "in_progress":
                # Finished with no review to decide; a reviewed case keeps its decision.
                next_case_status = "completed"
            elif status == "rejected":
                next_case_status = "rejected"
            elif status == "failed":
                next_case_status = "failed"
            elif status == "cancelled" and parent_case.status in (
                "in_progress",
                "waiting_maker",
                "waiting_checker",
            ):
                next_case_status = "open"  # nothing runs on it any more: it can be run again
            if next_case_status is not None:
                parent_case.status = next_case_status
                parent_case.updated_at = now
                await self._session.flush()

        if status in _TERMINAL_PIPELINE_STATUSES:
            run.finished_at = now
            run.dispatch_input = None
            await self._credits.finish_credit_reservations(run)
            await self._close_open_approval(run, now)

    async def _close_open_approval(self, run: PipelineRun, now: datetime) -> None:
        """A run that ends without its review decided closes that review: nobody can sign it later."""
        if run.latest_approval_id is None:
            return
        task = await self._session.get(
            ApprovalTask, run.latest_approval_id, with_for_update=True, populate_existing=True
        )
        if task is None or task.status not in OPEN_APPROVAL_STATES:
            return
        task.status = "cancelled"
        task.updated_at = now
        await self._audit.append(
            actor_sub="system:pipeline",
            account_id=run.account_id,
            module="core",
            action="approval.cancelled",
            resource_id=task.id,
            detail={"case_id": task.case_id, "pipeline_id": run.id, "pipeline_status": run.status},
        )

    async def get_idp_handoff(
        self, request: FinalizeIdpStageInput
    ) -> FinalizeIdpStageOutput | None:
        row = await self._stage_receipt(request.pipeline_id, request.stage_index)
        if row is None:
            return None
        if row.case_id != request.case_id or row.account_id != request.account_id:
            raise ConflictError("The stage receipt belongs to another case.")
        return self._idp_handoff(row, request.stage.kind)

    async def _stage_receipt(self, pipeline_id: str, index: int) -> PipelineStageResult | None:
        return await self._session.scalar(
            select(PipelineStageResult)
            .options(undefer(PipelineStageResult.idp_handoff))
            .where(
                PipelineStageResult.pipeline_run_id == pipeline_id,
                PipelineStageResult.stage_index == index,
            )
        )

    async def _resolve_fraud_inspected_at(
        self, pipeline_id: str, output: dict[str, Any], now: datetime
    ) -> str:
        reused_idx = output.get("reused_from_stage_index")
        if isinstance(reused_idx, int) and not isinstance(reused_idx, bool):
            origin = await self._stage_receipt(pipeline_id, reused_idx)
            if origin is not None:
                origin_ts = (origin.output or {}).get("inspected_at")
                return origin_ts if isinstance(origin_ts, str) else origin.created_at.isoformat()
        existing_ts = output.get("inspected_at")
        return existing_ts if isinstance(existing_ts, str) else now.isoformat()

    @staticmethod
    def _idp_handoff(row: PipelineStageResult, kind: str) -> FinalizeIdpStageOutput:
        if row.stage_kind != kind or row.idp_handoff is None:
            raise ConflictError("The original extraction handoff is unavailable.")
        return FinalizeIdpStageOutput.model_validate(row.idp_handoff)

    async def record_idp_stage(
        self, record: PipelineStageRecord, summary: FinalizeIdpStageOutput
    ) -> FinalizeIdpStageOutput:
        row = await self._record_stage_result(record, summary)
        return self._idp_handoff(row, record.stage_kind)

    async def commit_idp_split(
        self,
        *,
        record: PipelineStageRecord,
        summary: FinalizeIdpStageOutput,
        children: list[SplitChildPlan],
        actor_sub: str,
        fraud_hourly_limit: int = 0,
    ) -> tuple[FinalizeIdpStageOutput, bool]:
        """Atomically transfer parent's hold into all child cases/runs and record the split stage.

        Returns ``(handoff, committed_new)``. When an earlier attempt already committed the stage,
        returns ``(existing_handoff, False)`` so callers can clean up redundant S3 uploads.
        """
        run = await self._session.get(
            PipelineRun, record.pipeline_id, with_for_update=True, populate_existing=True
        )
        if run is None:
            raise NotFoundError(f"Pipeline {record.pipeline_id} was not found.")
        if run.case_id != record.case_id or run.account_id != record.account_id:
            raise ConflictError("The stage result does not belong to this pipeline's case.")
        existing = await self._stage_receipt(record.pipeline_id, record.stage_index)
        if existing is not None:
            await self._session.commit()
            return self._idp_handoff(existing, record.stage_kind), False
        if run.finished_at is not None:
            raise ConflictError(_TERMINAL_STATE_ERROR)

        now = datetime.now(UTC)
        try:
            await self._admit_split_children(
                run=run,
                stage_index=record.stage_index,
                children=children,
                fraud_hourly_limit=fraud_hourly_limit,
            )
            for child in children:
                await self._insert_split_child(
                    child=child,
                    account_id=run.account_id,
                    actor_sub=actor_sub,
                    now=now,
                )
            row = PipelineStageResult(
                id=new_id("stg"),
                pipeline_run_id=record.pipeline_id,
                case_id=record.case_id,
                account_id=record.account_id,
                stage_index=record.stage_index,
                stage_kind=record.stage_kind,
                status=record.status,
                analysis_id=record.analysis_id,
                risk_score=record.risk_score,
                severity=record.severity,
                requires_four_eyes=record.requires_four_eyes,
                output=dict(record.output),
                idp_handoff=summary.model_dump(mode="json"),
                created_at=now,
            )
            self._session.add(row)
            next_index = record.stage_index + 1
            _set_active_stage(run, next_index if next_index < len(run.stages) else None, now)
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise
        return summary, True

    async def _admit_split_children(
        self,
        *,
        run: PipelineRun,
        stage_index: int,
        children: list[SplitChildPlan],
        fraud_hourly_limit: int,
    ) -> None:
        account = run.account_id
        if account is None:
            return
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"repody_core_credit_admission:{account}"},
        )
        fraud_children = sum(1 for child in children if child.has_fraud_stage)
        if fraud_hourly_limit > 0 and fraud_children > 0:
            delay = await self._fraud_batch_retry_after(
                account=account, limit=fraud_hourly_limit, needed=fraud_children
            )
            if delay is not None:
                raise FraudRateLimitError(delay)
        parent_hold = await self._session.get(CreditReservation, (run.id, stage_index))
        if parent_hold is not None:
            if not parent_hold.started:
                raise ConflictError(
                    "Extraction usage does not match the stage's credit reservation."
                )
            await self._session.delete(parent_hold)
            await self._session.flush()
        total_needed = sum(sum(child.credit_holds.values()) for child in children)
        if total_needed > 0:
            available = await self._credits.available_credits(account)
            if available < total_needed:
                raise CoreError(
                    402,
                    f"This split needs {total_needed} credits. Available: {available}.",
                    code="not_enough_credits",
                    params={"needed": total_needed, "available": available},
                )

    async def _fraud_batch_retry_after(
        self, *, account: str, limit: int, needed: int
    ) -> int | None:
        """Return seconds until ``needed`` fraud runs fit inside the account's hourly ``limit``."""
        if needed > limit:
            return 3600
        return await self.fraud_retry_after(account=account, limit=limit - needed + 1)

    async def _insert_split_child(
        self,
        *,
        child: SplitChildPlan,
        account_id: str | None,
        actor_sub: str,
        now: datetime,
    ) -> None:
        self._session.add(
            Case(
                id=child.case_id,
                account_id=account_id,
                external_ref=child.external_ref,
                input_payload=child.input_payload,
                status="in_progress",
                created_by=actor_sub,
                created_at=now,
                updated_at=now,
            )
        )
        self._session.add(
            Artifact(
                id=child.artifact_id,
                case_id=child.case_id,
                module="core",
                kind="source_document",
                storage_key=child.artifact.storage_key,
                bucket=child.artifact.bucket,
                sha256=child.artifact.sha256,
                mime_type=child.artifact.mime_type,
                byte_size=child.artifact.byte_size,
                page_count=child.artifact.page_count,
                position=0,
                created_at=now,
            )
        )
        self._session.add(
            PipelineRun(
                id=child.pipeline_id,
                case_id=child.case_id,
                account_id=account_id,
                kind="pipeline",
                idempotency_key=child.idempotency_key,
                request_sha256=child.request_sha256,
                stages=child.stages,
                status="queued",
                current_stage_index=None,
                current_stage_kind=None,
                stage_started_at=None,
                hatchet_run_id=None,
                error=None,
                latest_approval_id=None,
                dispatch_input=child.dispatch_input.model_dump(mode="json"),
                created_at=now,
                finished_at=None,
            )
        )
        await self._session.flush()
        if account_id is not None and child.credit_holds:
            self._session.add_all(
                CreditReservation(
                    pipeline_id=child.pipeline_id,
                    stage_index=stage,
                    account_id=account_id,
                    amount=amount,
                )
                for stage, amount in child.credit_holds.items()
            )
        await self._audit.append(
            actor_sub=actor_sub,
            account_id=account_id,
            module="core",
            action="case.created",
            resource_id=child.case_id,
            detail={"artifact_count": 1},
        )
        await self._audit.append(
            actor_sub=actor_sub,
            account_id=account_id,
            module="core",
            action="pipeline.started",
            resource_id=child.pipeline_id,
            detail={"case_id": child.case_id, "kind": "pipeline", "stage_count": len(child.stages)},
        )

    async def record_stage_result(self, record: PipelineStageRecord) -> StageResultResponse:
        return StageResultResponse.model_validate(await self._record_stage_result(record, None))

    async def _record_stage_result(
        self, record: PipelineStageRecord, summary: FinalizeIdpStageOutput | None
    ) -> PipelineStageResult:
        run = await self._session.get(
            PipelineRun, record.pipeline_id, with_for_update=True, populate_existing=True
        )
        if run is None:
            raise NotFoundError(f"Pipeline {record.pipeline_id} was not found.")
        if run.case_id != record.case_id or run.account_id != record.account_id:
            raise ConflictError("The stage result does not belong to this pipeline's case.")
        existing = await self._stage_receipt(record.pipeline_id, record.stage_index)
        if existing is not None:
            await self._session.commit()
            return existing
        if run.finished_at is not None:
            raise ConflictError(_TERMINAL_STATE_ERROR)
        if record.generated_artifacts:
            # Serialize artifact positions across independent runs of one case.
            await self._session.get(Case, run.case_id, with_for_update={"key_share": True})
        now = datetime.now(UTC)
        stage_output = dict(record.output)
        if record.stage_kind in _FRAUD_STAGE_KINDS:
            stage_output["inspected_at"] = await self._resolve_fraud_inspected_at(
                record.pipeline_id, stage_output, now
            )
        row = PipelineStageResult(
            id=new_id("stg"),
            pipeline_run_id=record.pipeline_id,
            case_id=record.case_id,
            account_id=record.account_id,
            stage_index=record.stage_index,
            stage_kind=record.stage_kind,
            status=record.status,
            analysis_id=record.analysis_id,
            risk_score=record.risk_score,
            severity=record.severity,
            requires_four_eyes=record.requires_four_eyes,
            output=stage_output,
            idp_handoff=summary.model_dump(mode="json") if summary else None,
            created_at=now,
        )
        self._session.add(row)
        next_index = record.stage_index + 1
        _set_active_stage(run, next_index if next_index < len(run.stages) else None, now)
        if record.stage_kind in {"idp_documents", "published_idp_workflow"}:
            await self._credits.settle_credit_stage(run, record.stage_index, record.metered_pages)

        if record.case_contents is not None:
            await self._session.execute(
                update(Case)
                .where(
                    Case.id == run.case_id,
                    Case.status.not_in(("approved", "rejected")),
                )
                .values(**record.case_contents.model_dump(mode="json"))
            )

        if record.generated_artifacts:
            existing_ids = set(
                await self._session.scalars(
                    select(Artifact.id).where(Artifact.case_id == run.case_id)
                )
            )
            next_pos = len(existing_ids)
            for ref in record.generated_artifacts:
                if ref.artifact_id in existing_ids:
                    continue
                existing_ids.add(ref.artifact_id)
                self._session.add(
                    Artifact(
                        id=ref.artifact_id,
                        case_id=record.case_id,
                        module=ref.module,
                        kind=ref.kind,
                        storage_key=ref.storage_key,
                        bucket=ref.bucket,
                        sha256=ref.sha256,
                        mime_type=ref.mime_type,
                        byte_size=ref.byte_size,
                        position=next_pos,
                        source_artifact_id=ref.source_artifact_id,
                        page=ref.page,
                        created_at=now,
                    )
                )
                next_pos += 1

        await self._session.commit()
        return row

    async def cancel_pipeline_run(
        self,
        pipeline_id: str,
        *,
        account: str | None,
        actor_sub: str,
        can_check: bool = True,
    ) -> PipelineRunResponse:
        stmt = (
            select(PipelineRun)
            .options(selectinload(PipelineRun.stage_results))
            .where(PipelineRun.id == pipeline_id)
            .with_for_update(of=PipelineRun)
            .execution_options(populate_existing=True)
        )
        if account is not None:
            stmt = stmt.join(Case, Case.id == PipelineRun.case_id).where(Case.account_id == account)
        run = await self._session.scalar(stmt)
        if run is None:
            raise NotFoundError(f"Pipeline {pipeline_id} was not found.")
        if run.finished_at is not None:
            if run.status == "cancelled":
                await self._session.commit()
                return PipelineRunResponse.model_validate(run)
            raise ConflictError(_TERMINAL_STATE_ERROR, code="run_finished")
        if (
            run.status == "waiting_approval"
            and run.latest_approval_id is not None
            and not can_check
        ):
            open_task_status = await self._session.scalar(
                select(ApprovalTask.status).where(ApprovalTask.id == run.latest_approval_id)
            )
            if open_task_status == "waiting_checker":
                raise ForbiddenError(
                    "Only a checker or administrator can cancel a run awaiting Checker decision."
                )
        if run.hatchet_run_id:
            _request_cancellation(run, run.hatchet_run_id)
        await self._update_pipeline_status(run, "cancelled")
        await self._audit.append(
            actor_sub=actor_sub,
            account_id=run.account_id,
            module="core",
            action="pipeline.cancelled",
            resource_id=run.id,
            detail={"case_id": run.case_id},
        )
        await self._session.commit()
        return PipelineRunResponse.model_validate(run)

    async def get_pipeline_run(
        self,
        pipeline_id: str,
        *,
        account: str | None,
    ) -> PipelineRunResponse | None:
        stmt = (
            select(PipelineRun)
            .options(selectinload(PipelineRun.stage_results))
            .where(PipelineRun.id == pipeline_id)
        )
        if account is not None:
            stmt = stmt.join(Case, Case.id == PipelineRun.case_id).where(Case.account_id == account)
        run = await self._session.scalar(stmt)
        return PipelineRunResponse.model_validate(run) if run else None

    async def list_case_pipelines(
        self,
        case_id: str,
        *,
        account: str | None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[PipelineRunResponse]:
        stmt = (
            select(PipelineRun)
            .options(selectinload(PipelineRun.stage_results))
            .where(PipelineRun.case_id == case_id)
            .order_by(PipelineRun.created_at.desc(), PipelineRun.id.desc())
            .limit(limit)
            .offset(offset)
        )
        if account is not None:
            stmt = stmt.join(Case, Case.id == PipelineRun.case_id).where(Case.account_id == account)
        runs = list(await self._session.scalars(stmt))
        return [PipelineRunResponse.model_validate(run) for run in runs]

    async def fraud_retry_after(
        self, *, account: str, limit: int, exclude_id: str | None = None
    ) -> int | None:
        """The limit-th newest run expires when another submission can fit."""
        now = datetime.now(UTC)
        window = timedelta(hours=1)
        query = select(PipelineRun.created_at).where(
            PipelineRun.account_id == account,
            PipelineRun.created_at > now - window,
            or_(
                PipelineRun.kind == "fraud_scan",
                *(PipelineRun.stages.contains([{"kind": kind}]) for kind in _FRAUD_STAGE_KINDS),
            ),
        )
        if exclude_id is not None:
            query = query.where(PipelineRun.id != exclude_id)
        boundary = await self._session.scalar(
            query.order_by(PipelineRun.created_at.desc()).offset(limit - 1).limit(1)
        )
        if boundary is None:
            return None
        return max(1, ceil((boundary + window - now).total_seconds()))
