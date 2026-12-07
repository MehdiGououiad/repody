"""Pipelines, stage results, and Fraud analysis read repository mixin."""

from datetime import UTC, datetime
from typing import Any

from pydantic import TypeAdapter
from sqlalchemy import Text, case, cast, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from repody_common.contracts import ArtifactRef, FraudFinding, FraudSeverity
from repody_common.ids import new_id
from repody_core.domain.errors import (
    ConflictError,
    DuplicatePipelineSubmissionError,
    NotFoundError,
)
from repody_core.infra.models import Artifact, Case, PipelineRun, PipelineStageResult
from repody_core.infra.repos.audit import AuditRepo
from repody_core.infra.repos.credits import CreditsRepo
from repody_core.schemas.cases import CaseStatus, PipelineStatus
from repody_core.schemas.fraud import (
    SEVERITY_KEYS,
    FraudAnalysisDetail,
    FraudAnalysisListResponse,
    FraudAnalysisMode,
    FraudAnalysisSummary,
)
from repody_core.schemas.pipelines import (
    PipelineKind,
    PipelineRunResponse,
    PipelineStageRecord,
    PipelineTaskInput,
    RecordedPipelineStage,
    StageResultResponse,
)

_STAGES_ADAPTER: TypeAdapter[list[RecordedPipelineStage]] = TypeAdapter(list[RecordedPipelineStage])
_FRAUD_STAGE_KINDS = ("fraud_scan", "fraud_pre_check", "fraud_post_verify")
_TERMINAL_PIPELINE_STATUSES = frozenset({"done", "rejected", "failed", "cancelled"})
_TERMINAL_STATE_ERROR = "Pipeline already reached a terminal state."
_STAGE_KIND_TO_MODE: dict[str, FraudAnalysisMode] = {
    "fraud_scan": "standalone",
    "fraud_pre_check": "pre_check",
    "fraud_post_verify": "post_verify",
}


def stage_result_to_schema(row: PipelineStageResult) -> StageResultResponse:
    return StageResultResponse(
        id=row.id,
        stage_index=row.stage_index,
        stage_kind=row.stage_kind,
        status=row.status,
        analysis_id=row.analysis_id,
        risk_score=row.risk_score,
        severity=row.severity,
        requires_four_eyes=row.requires_four_eyes,
        short_circuit_recommended=row.short_circuit_recommended,
        output=dict(row.output or {}),
        created_at=row.created_at,
    )


def pipeline_to_schema(run: PipelineRun) -> PipelineRunResponse:
    return PipelineRunResponse(
        id=run.id,
        case_id=run.case_id,
        kind=run.kind,
        stages=_STAGES_ADAPTER.validate_python(run.stages or []),
        status=run.status,
        hatchet_run_id=run.hatchet_run_id,
        error=run.error,
        latest_approval_id=run.latest_approval_id,
        stage_results=[stage_result_to_schema(r) for r in run.stage_results],
        created_at=run.created_at,
        finished_at=run.finished_at,
    )


def _stage_row_to_fraud_summary(row: PipelineStageResult) -> FraudAnalysisSummary:
    out = row.output or {}
    findings = out.get("findings") or []
    artifacts = out.get("generated_artifacts") or []
    return FraudAnalysisSummary(
        id=row.analysis_id or row.id,
        case_id=row.case_id,
        pipeline_id=row.pipeline_run_id,
        mode=_STAGE_KIND_TO_MODE.get(row.stage_kind, "standalone"),
        created_at=row.created_at,
        source_filenames=list(out.get("source_filenames") or []),
        risk_score=int(row.risk_score or 0),
        severity=row.severity or "clean",
        findings_count=len(findings) if isinstance(findings, list) else 0,
        short_circuit_recommended=bool(row.short_circuit_recommended),
        requires_four_eyes=bool(row.requires_four_eyes),
        artifact_count=len(artifacts) if isinstance(artifacts, list) else 0,
        document_type=str(out.get("document_type") or "generic"),
        policy_version=out.get("policy_version"),
        decision_band=out.get("decision_band"),
        score_breakdown=out.get("score_breakdown"),
    )


def _stage_row_to_fraud_detail(row: PipelineStageResult) -> FraudAnalysisDetail:
    out = row.output or {}
    return FraudAnalysisDetail(
        id=row.analysis_id or row.id,
        case_id=row.case_id,
        pipeline_id=row.pipeline_run_id,
        account_id=row.account_id,
        mode=_STAGE_KIND_TO_MODE.get(row.stage_kind, "standalone"),
        risk_score=int(row.risk_score or 0),
        severity=row.severity or "clean",
        short_circuit_recommended=bool(row.short_circuit_recommended),
        requires_four_eyes=bool(row.requires_four_eyes),
        findings=[FraudFinding.model_validate(item) for item in out.get("findings") or []],
        generated_artifacts=[
            ArtifactRef.model_validate(item) for item in out.get("generated_artifacts") or []
        ],
        source_filenames=list(out.get("source_filenames") or []),
        explanation=out.get("explanation"),
        document_type=str(out.get("document_type") or "generic"),
        policy_version=out.get("policy_version"),
        decision_band=out.get("decision_band"),
        score_breakdown=out.get("score_breakdown"),
        created_at=row.created_at,
    )


class PipelinesRepo:
    def __init__(self, session: AsyncSession, audit: AuditRepo, credits: CreditsRepo) -> None:
        self._session = session
        self._audit = audit
        self._credits = credits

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
        idempotency_key: str | None = None,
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
            idempotency_key=idempotency_key,
            stages=stages,
            status="queued",
            hatchet_run_id=None,
            error=None,
            latest_approval_id=None,
            dispatch_input=dispatch_input.model_dump(mode="json"),
            created_at=now,
            finished_at=None,
            stage_results=[],
        )
        # Global lock hierarchy: 1) row locks -> 2) credit_admission -> 3) audit_chain.
        # Flush the pipeline row, reserve credits, then append audit rows so concurrent
        # submissions never deadlock.
        self._session.add(run)
        try:
            await self._session.flush()
            if credit_holds and account_id is not None:
                await self._credits.reserve_credits(pipeline_id, account_id, credit_holds)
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
            await self._session.commit()
        except IntegrityError:
            await self._session.rollback()
            if idempotency_key is not None:
                existing = await self.find_pipeline_by_idempotency_key(
                    kind=kind, account=account_id, idempotency_key=idempotency_key
                )
                if existing is not None:
                    raise DuplicatePipelineSubmissionError(existing) from None
            raise
        except Exception:
            await self._session.rollback()
            raise
        return pipeline_to_schema(run)

    async def find_pipeline_by_idempotency_key(
        self,
        *,
        kind: PipelineKind,
        account: str | None,
        idempotency_key: str,
    ) -> PipelineRunResponse | None:
        stmt = (
            select(PipelineRun)
            .options(selectinload(PipelineRun.stage_results))
            .where(
                PipelineRun.kind == kind,
                PipelineRun.idempotency_key == idempotency_key,
                PipelineRun.account_id == account
                if account is not None
                else PipelineRun.account_id.is_(None),
            )
            .limit(1)
        )
        run = await self._session.scalar(stmt)
        return pipeline_to_schema(run) if run else None

    async def pending_pipeline_dispatches(self, limit: int) -> list[tuple[str, dict[str, Any]]]:
        """Queued runs Hatchet never acknowledged, oldest first, with their raw task input: the
        caller validates each one, so one bad row cannot stop the others."""
        rows = await self._session.execute(
            select(PipelineRun.id, PipelineRun.dispatch_input)
            .where(
                PipelineRun.hatchet_run_id.is_(None),
                PipelineRun.dispatch_input.is_not(None),
                PipelineRun.status == "queued",
            )
            .order_by(PipelineRun.dispatch_attempts, PipelineRun.created_at)
            .limit(limit)
        )
        return [(pipeline_id, payload) for pipeline_id, payload in rows if payload is not None]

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
                run, "failed", error="The pipeline could not be started."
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
            run.hatchet_run_id = hatchet_run_id
            run.dispatch_input = None
        await self._session.commit()
        return pipeline_to_schema(run)

    async def set_pipeline_status(
        self,
        pipeline_id: str,
        status: PipelineStatus,
        *,
        hatchet_run_id: str | None = None,
        error: str | None = None,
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
            run.hatchet_run_id = hatchet_run_id
            run.dispatch_input = None
        await self._update_pipeline_status(
            run, status, error=error, latest_approval_id=latest_approval_id
        )
        await self._session.commit()

    async def _update_pipeline_status(
        self,
        run: PipelineRun,
        status: PipelineStatus,
        *,
        error: str | None = None,
        latest_approval_id: str | None = None,
    ) -> None:
        now = datetime.now(UTC)
        run.status = status
        if error is not None:
            run.error = error
        if latest_approval_id is not None:
            run.latest_approval_id = latest_approval_id
        if status in _TERMINAL_PIPELINE_STATUSES:
            run.finished_at = now
            run.dispatch_input = None
            await self._credits.finish_credit_reservations(run)

        parent_case = await self._session.get(Case, run.case_id)
        if parent_case is not None:
            next_case_status: CaseStatus | None = None
            if status == "running" and parent_case.status == "open":
                next_case_status = "in_progress"
            elif status == "waiting_approval" and parent_case.status in ("open", "in_progress"):
                next_case_status = "waiting_maker"
            elif status == "rejected":
                next_case_status = "rejected"
            elif status == "failed":
                next_case_status = "failed"
            if next_case_status is not None:
                parent_case.status = next_case_status
                parent_case.updated_at = now

    async def record_stage_result(
        self,
        record: PipelineStageRecord,
    ) -> StageResultResponse:
        run = await self._session.get(
            PipelineRun, record.pipeline_id, with_for_update=True, populate_existing=True
        )
        if run is None:
            raise NotFoundError(f"Pipeline {record.pipeline_id} was not found.")
        if run.case_id != record.case_id or run.account_id != record.account_id:
            raise ConflictError("The stage result does not belong to this pipeline's case.")
        existing = await self._session.scalar(
            select(PipelineStageResult).where(
                PipelineStageResult.pipeline_run_id == record.pipeline_id,
                PipelineStageResult.stage_index == record.stage_index,
            )
        )
        if existing is not None:
            await self._session.commit()
            return stage_result_to_schema(existing)
        if run.finished_at is not None:
            raise ConflictError(_TERMINAL_STATE_ERROR)
        if record.generated_artifacts:
            # Serialize artifact positions across independent runs of one case.
            await self._session.get(Case, run.case_id, with_for_update={"key_share": True})
        now = datetime.now(UTC)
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
            short_circuit_recommended=record.short_circuit_recommended,
            output=record.output,
            created_at=now,
        )
        self._session.add(row)
        if record.stage_kind in {"idp_documents", "published_idp_workflow"}:
            await self._credits.settle_credit_stage(run, record.stage_index, record.metered_pages)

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
        return stage_result_to_schema(row)

    async def cancel_pipeline_run(
        self,
        pipeline_id: str,
        *,
        account: str | None,
        actor_sub: str,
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
                return pipeline_to_schema(run)
            raise ConflictError(_TERMINAL_STATE_ERROR)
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
        return pipeline_to_schema(run)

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
        return pipeline_to_schema(run) if run else None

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
        return [pipeline_to_schema(run) for run in runs]

    async def count_recent_fraud_scans(self, *, account: str, since: datetime) -> int:
        count = await self._session.scalar(
            select(func.count(PipelineRun.id)).where(
                PipelineRun.account_id == account,
                PipelineRun.created_at >= since,
                or_(
                    PipelineRun.kind == "fraud_scan",
                    PipelineRun.stages.contains([{"kind": "fraud_scan"}]),
                    PipelineRun.stages.contains([{"kind": "fraud_pre_check"}]),
                    PipelineRun.stages.contains([{"kind": "fraud_post_verify"}]),
                ),
            )
        )
        return int(count or 0)

    async def list_fraud_analyses(
        self,
        *,
        account: str | None,
        severity: FraudSeverity | None = None,
        q: str | None = None,
        requires_four_eyes: bool | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> FraudAnalysisListResponse:
        facet_filters: list[Any] = [PipelineStageResult.stage_kind.in_(_FRAUD_STAGE_KINDS)]
        if account is not None:
            facet_filters.append(PipelineStageResult.account_id == account)
        if q:
            facet_filters.append(
                or_(
                    PipelineStageResult.analysis_id.icontains(q, autoescape=True),
                    PipelineStageResult.case_id.icontains(q, autoescape=True),
                    PipelineStageResult.pipeline_run_id.icontains(q, autoescape=True),
                    cast(PipelineStageResult.output["source_filenames"], Text).icontains(
                        q, autoescape=True
                    ),
                )
            )

        facet_rows = (
            await self._session.execute(
                select(
                    PipelineStageResult.severity,
                    func.count(PipelineStageResult.id),
                    func.coalesce(
                        func.sum(
                            case((PipelineStageResult.requires_four_eyes.is_(True), 1), else_=0)
                        ),
                        0,
                    ),
                )
                .where(*facet_filters)
                .group_by(PipelineStageResult.severity)
            )
        ).all()
        counts_by_severity: dict[FraudSeverity, int] = dict.fromkeys(SEVERITY_KEYS, 0)
        requires_four_eyes_count = 0
        for sev, cnt, fe_cnt in facet_rows:
            if sev in counts_by_severity:
                counts_by_severity[sev] = int(cnt)
            requires_four_eyes_count += int(fe_cnt or 0)

        list_filters = [*facet_filters]
        if severity is not None:
            list_filters.append(PipelineStageResult.severity == severity)
        if requires_four_eyes is not None:
            list_filters.append(PipelineStageResult.requires_four_eyes.is_(requires_four_eyes))

        total = int(
            (
                await self._session.scalar(
                    select(func.count(PipelineStageResult.id)).where(*list_filters)
                )
            )
            or 0
        )
        if total == 0:
            return FraudAnalysisListResponse(
                items=[],
                total=0,
                counts_by_severity=counts_by_severity,
                requires_four_eyes_count=requires_four_eyes_count,
            )

        rows = list(
            await self._session.scalars(
                select(PipelineStageResult)
                .where(*list_filters)
                .order_by(PipelineStageResult.created_at.desc(), PipelineStageResult.id.desc())
                .offset(offset)
                .limit(limit)
            )
        )
        return FraudAnalysisListResponse(
            items=[_stage_row_to_fraud_summary(row) for row in rows],
            total=total,
            counts_by_severity=counts_by_severity,
            requires_four_eyes_count=requires_four_eyes_count,
        )

    async def get_fraud_analysis(
        self,
        analysis_id: str,
        *,
        account: str | None,
    ) -> FraudAnalysisDetail | None:
        stmt = (
            select(PipelineStageResult)
            .where(
                PipelineStageResult.stage_kind.in_(_FRAUD_STAGE_KINDS),
                or_(
                    PipelineStageResult.analysis_id == analysis_id,
                    PipelineStageResult.pipeline_run_id == analysis_id,
                    PipelineStageResult.id == analysis_id,
                ),
            )
            .order_by(PipelineStageResult.stage_index.desc())
            .limit(1)
        )
        if account is not None:
            stmt = stmt.where(PipelineStageResult.account_id == account)
        row = await self._session.scalar(stmt)
        return _stage_row_to_fraud_detail(row) if row else None
