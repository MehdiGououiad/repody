"""SQLAlchemy 2.1 async repository implementing ``CoreStore``."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from repody_common.contracts import FourEyesDecision
from repody_common.ids import new_id
from repody_core.infra.models import (
    ApprovalTask,
    Artifact,
    AuditEvent,
    Case,
    FieldOverride,
    PipelineRun,
)
from repody_core.schemas.approvals import (
    ApprovalListResponse,
    ApprovalStatus,
    ApprovalTaskResponse,
    FieldOverrideInput,
    FieldOverrideResponse,
)
from repody_core.schemas.audit import AuditEventResponse, PlatformCounts
from repody_core.schemas.cases import (
    ArtifactResponse,
    CaseListResponse,
    CaseResponse,
    CaseStatus,
    CaseSummaryOut,
    CreateCaseRequest,
    PipelineStatus,
)
from repody_core.schemas.errors import ConflictError, FourEyesViolationError, NotFoundError
from repody_core.schemas.hashing import GENESIS_HASH, compute_event_hash
from repody_core.schemas.pipelines import PipelineRunResponse, PipelineTaskInput


def _like_pattern(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _case_to_schema(case: Case) -> CaseResponse:
    return CaseResponse(
        id=case.id,
        account_id=case.account_id,
        external_ref=case.external_ref,
        input_payload=case.input_payload,
        status=case.status,
        created_by=case.created_by,
        created_at=case.created_at,
        updated_at=case.updated_at,
        artifacts=[
            ArtifactResponse(
                id=a.id,
                case_id=a.case_id,
                module=a.module,
                kind=a.kind,
                storage_key=a.storage_key,
                bucket=a.bucket,
                sha256=a.sha256,
                mime_type=a.mime_type,
                byte_size=a.byte_size,
                created_at=a.created_at,
            )
            for a in case.artifacts
        ],
    )


def _pipeline_to_schema(run: PipelineRun) -> PipelineRunResponse:
    return PipelineRunResponse(
        id=run.id,
        case_id=run.case_id,
        stages=run.stages,
        status=run.status,
        hatchet_run_id=run.hatchet_run_id,
        created_at=run.created_at,
        finished_at=run.finished_at,
    )


def _approval_to_schema(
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


class SqlCoreStore:
    """Postgres-backed ``CoreStore`` with hash-chained audit logging."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _lock_audit_chain(self) -> None:
        """Serialize hash-chain appends on PostgreSQL so concurrent writers cannot fork."""
        bind = self._session.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            await self._session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext('repody_core_audit_events'))")
            )

    async def _append_audit(
        self,
        *,
        actor_sub: str,
        account_id: str | None,
        module: str,
        action: str,
        resource_id: str,
        detail: dict[str, Any],
    ) -> AuditEvent:
        await self._lock_audit_chain()
        prev_hash = (
            await self._session.scalar(
                select(AuditEvent.event_hash).order_by(AuditEvent.seq.desc()).limit(1)
            )
        ) or GENESIS_HASH
        event_id = new_id("evt")
        now = datetime.now(UTC)
        event_hash = compute_event_hash(
            prev_hash,
            event_id=event_id,
            actor_sub=actor_sub,
            account_id=account_id,
            module=module,
            action=action,
            resource_id=resource_id,
            detail=detail,
            created_at_iso=now.isoformat(),
        )
        row = AuditEvent(
            id=event_id,
            actor_sub=actor_sub,
            account_id=account_id,
            module=module,
            action=action,
            resource_id=resource_id,
            detail=detail,
            prev_hash=prev_hash,
            event_hash=event_hash,
            created_at=now,
        )
        self._session.add(row)
        return row

    async def create_case(
        self,
        *,
        case_id: str,
        actor_sub: str,
        request: CreateCaseRequest,
    ) -> CaseResponse:
        now = datetime.now(UTC)
        case = Case(
            id=case_id,
            account_id=request.account_id,
            external_ref=request.external_ref,
            input_payload=request.input_payload,
            status="open",
            created_by=actor_sub,
            created_at=now,
            updated_at=now,
            artifacts=[
                Artifact(
                    id=new_id("art"),
                    case_id=case_id,
                    module=item.module,
                    kind=item.kind,
                    storage_key=item.storage_key,
                    bucket=item.bucket,
                    sha256=item.sha256,
                    mime_type=item.mime_type,
                    byte_size=item.byte_size,
                    created_at=now,
                )
                for item in request.artifacts
            ],
        )
        self._session.add(case)
        await self._append_audit(
            actor_sub=actor_sub,
            account_id=request.account_id,
            module="core",
            action="case.created",
            resource_id=case_id,
            detail={"artifact_count": len(request.artifacts)},
        )
        await self._session.commit()
        await self._session.refresh(case, attribute_names=["artifacts"])
        return _case_to_schema(case)

    async def get_case(self, case_id: str, *, account: str | None) -> CaseResponse | None:
        stmt = select(Case).options(selectinload(Case.artifacts)).where(Case.id == case_id)
        if account is not None:
            stmt = stmt.where(Case.account_id == account)
        case = await self._session.scalar(stmt)
        return _case_to_schema(case) if case else None

    async def list_cases(
        self,
        *,
        account: str | None,
        status: CaseStatus | None = None,
        q: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> CaseListResponse:
        filters: list[Any] = []
        if account is not None:
            filters.append(Case.account_id == account)
        if status is not None:
            filters.append(Case.status == status)
        if q:
            pattern = _like_pattern(q)
            filters.append(
                or_(
                    Case.external_ref.ilike(pattern, escape="\\"),
                    Case.id.ilike(pattern, escape="\\"),
                )
            )

        total = int((await self._session.scalar(select(func.count(Case.id)).where(*filters))) or 0)
        if total == 0:
            return CaseListResponse(items=[], total=0)

        cases = list(
            await self._session.scalars(
                select(Case)
                .where(*filters)
                .order_by(Case.created_at.desc(), Case.id.desc())
                .offset(offset)
                .limit(limit)
            )
        )
        if not cases:
            return CaseListResponse(items=[], total=total)

        case_ids = [case.id for case in cases]
        art_rows = (
            await self._session.execute(
                select(Artifact.case_id, func.count(Artifact.id))
                .where(Artifact.case_id.in_(case_ids))
                .group_by(Artifact.case_id)
            )
        ).all()
        artifact_counts = {cid: int(cnt) for cid, cnt in art_rows}

        ranked = (
            select(
                ApprovalTask.case_id.label("case_id"),
                ApprovalTask.id.label("approval_id"),
                ApprovalTask.status.label("approval_status"),
                func.row_number()
                .over(
                    partition_by=ApprovalTask.case_id,
                    order_by=(ApprovalTask.created_at.desc(), ApprovalTask.id.desc()),
                )
                .label("rn"),
            )
            .where(ApprovalTask.case_id.in_(case_ids))
            .subquery()
        )
        latest_rows = (
            await self._session.execute(
                select(ranked.c.case_id, ranked.c.approval_id, ranked.c.approval_status).where(
                    ranked.c.rn == 1
                )
            )
        ).all()
        latest_approvals: dict[str, tuple[str, ApprovalStatus]] = {
            cid: (aid, astatus) for cid, aid, astatus in latest_rows
        }

        items = [
            CaseSummaryOut(
                id=case.id,
                account_id=case.account_id,
                external_ref=case.external_ref,
                status=case.status,
                created_by=case.created_by,
                created_at=case.created_at,
                updated_at=case.updated_at,
                artifact_count=artifact_counts.get(case.id, 0),
                approval_id=latest_approvals[case.id][0] if case.id in latest_approvals else None,
                approval_status=(
                    latest_approvals[case.id][1] if case.id in latest_approvals else None
                ),
            )
            for case in cases
        ]
        return CaseListResponse(items=items, total=total)

    async def create_pipeline_run(
        self,
        *,
        pipeline_id: str,
        case_id: str,
        stages: list[dict[str, Any]],
        actor_sub: str,
        account_id: str | None,
        dispatch_input: PipelineTaskInput,
    ) -> PipelineRunResponse:
        now = datetime.now(UTC)
        run = PipelineRun(
            id=pipeline_id,
            case_id=case_id,
            stages=stages,
            status="queued",
            hatchet_run_id=None,
            dispatch_input=dispatch_input.model_dump(mode="json"),
            created_at=now,
            finished_at=None,
        )
        self._session.add(run)
        await self._append_audit(
            actor_sub=actor_sub,
            account_id=account_id,
            module="core",
            action="pipeline.started",
            resource_id=pipeline_id,
            detail={"case_id": case_id, "stage_count": len(stages)},
        )
        await self._session.commit()
        return _pipeline_to_schema(run)

    async def pending_pipeline_dispatches(self, limit: int) -> list[PipelineTaskInput]:
        inputs = await self._session.scalars(
            select(PipelineRun.dispatch_input)
            .where(PipelineRun.hatchet_run_id.is_(None), PipelineRun.dispatch_input.is_not(None))
            .order_by(PipelineRun.created_at)
            .limit(limit)
        )
        return [PipelineTaskInput.model_validate(payload) for payload in inputs]

    async def set_pipeline_hatchet_run(
        self,
        *,
        pipeline_id: str,
        hatchet_run_id: str,
    ) -> PipelineRunResponse:
        run = await self._session.get(PipelineRun, pipeline_id)
        if run is None:
            raise NotFoundError(f"Pipeline {pipeline_id} was not found.")
        run.hatchet_run_id = hatchet_run_id
        run.dispatch_input = None
        await self._session.commit()
        return _pipeline_to_schema(run)

    async def set_pipeline_status(self, pipeline_id: str, status: PipelineStatus) -> None:
        run = await self._session.get(PipelineRun, pipeline_id, with_for_update=True)
        if run is None:
            raise NotFoundError(f"Pipeline {pipeline_id} was not found.")
        if run.status == status:
            return
        if run.finished_at is not None:
            raise ConflictError("Pipeline already reached a terminal state.")
        run.status = status
        if status in ("done", "rejected", "failed"):
            run.finished_at = datetime.now(UTC)
        await self._session.commit()

    async def get_pipeline_run(
        self,
        pipeline_id: str,
        *,
        account: str | None,
    ) -> PipelineRunResponse | None:
        stmt = select(PipelineRun).where(PipelineRun.id == pipeline_id)
        if account is not None:
            stmt = stmt.join(Case, Case.id == PipelineRun.case_id).where(Case.account_id == account)
        run = await self._session.scalar(stmt)
        return _pipeline_to_schema(run) if run else None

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
        await self._append_audit(
            actor_sub=actor_sub,
            account_id=account_id,
            module="core",
            action="approval.created",
            resource_id=approval_id,
            detail={"case_id": case_id, "payload_sha256": payload_sha256},
        )
        await self._session.commit()
        return _approval_to_schema(task, [])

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
        return _approval_to_schema(task, overrides)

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
            items=[_approval_to_schema(task, overrides_by_task.get(task.id, [])) for task in tasks],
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

        await self._append_audit(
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
        task.updated_at = now
        case.status = case_status
        case.updated_at = now

        await self._append_audit(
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

    async def list_audit_events(
        self,
        *,
        account_id: str | None = None,
        case_id: str | None = None,
        after_seq: int = 0,
        limit: int = 200,
    ) -> list[AuditEventResponse]:
        stmt = select(AuditEvent).order_by(AuditEvent.seq.asc()).limit(limit)
        if after_seq > 0:
            stmt = stmt.where(AuditEvent.seq > after_seq)
        if account_id is not None:
            stmt = stmt.where(AuditEvent.account_id == account_id)
        if case_id is not None:
            stmt = stmt.where(
                or_(
                    AuditEvent.resource_id == case_id,
                    AuditEvent.detail["case_id"].astext == case_id,
                )
            )
        rows = list(await self._session.scalars(stmt))
        return [
            AuditEventResponse(
                seq=row.seq,
                id=row.id,
                actor_sub=row.actor_sub,
                account_id=row.account_id,
                module=row.module,
                action=row.action,
                resource_id=row.resource_id,
                detail=row.detail,
                prev_hash=row.prev_hash,
                event_hash=row.event_hash,
                created_at=row.created_at,
            )
            for row in rows
        ]

    async def get_platform_counts(self, *, account: str | None) -> PlatformCounts:
        cases_stmt = select(func.count(Case.id))
        approvals_stmt = select(ApprovalTask.status, func.count(ApprovalTask.id)).group_by(
            ApprovalTask.status
        )
        audit_stmt = select(func.count(AuditEvent.id))

        if account is not None:
            cases_stmt = cases_stmt.where(Case.account_id == account)
            approvals_stmt = approvals_stmt.join(Case, Case.id == ApprovalTask.case_id).where(
                Case.account_id == account
            )
            audit_stmt = audit_stmt.where(AuditEvent.account_id == account)

        total_cases = int((await self._session.scalar(cases_stmt)) or 0)
        approval_rows = (await self._session.execute(approvals_stmt)).all()
        by_status: dict[str, int] = {str(status): int(cnt) for status, cnt in approval_rows}
        audit_events_total = int((await self._session.scalar(audit_stmt)) or 0)

        return PlatformCounts(
            total_cases=total_cases,
            pending_maker=by_status.get("waiting_maker", 0),
            waiting_checker=by_status.get("waiting_checker", 0),
            approved=by_status.get("approved", 0),
            rejected=by_status.get("rejected", 0),
            returned_to_maker=by_status.get("returned_to_maker", 0),
            audit_events_total=audit_events_total,
        )
