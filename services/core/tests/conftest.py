"""Shared in-memory test doubles and pytest fixtures for ``repody-core`` tests."""

from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import TypeAdapter

from repody_common.contracts import (
    ArtifactRef,
    FourEyesApprovalEvent,
    FourEyesDecision,
    FraudFinding,
    FraudSeverity,
)
from repody_common.entitlements import (
    EntitlementState,
    LicenseClaims,
    ModuleId,
    sign_license_token,
    verify_license_token,
)
from repody_common.ids import new_id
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
from repody_core.schemas.errors import ConflictError, NotFoundError
from repody_core.schemas.fraud import (
    SEVERITY_KEYS,
    FraudAnalysisDetail,
    FraudAnalysisListResponse,
    FraudAnalysisMode,
    FraudAnalysisSummary,
)
from repody_core.schemas.hashing import GENESIS_HASH, compute_event_hash
from repody_core.schemas.pipelines import (
    PipelineKind,
    PipelineRunResponse,
    PipelineStage,
    PipelineStageRecord,
    PipelineTaskInput,
    StageResultResponse,
)

_STAGES_ADAPTER: TypeAdapter[list[PipelineStage]] = TypeAdapter(list[PipelineStage])
_FRAUD_STAGE_KINDS = ("fraud_scan", "fraud_pre_check", "fraud_post_verify")
_STAGE_KIND_TO_MODE: dict[str, FraudAnalysisMode] = {
    "fraud_scan": "standalone",
    "fraud_pre_check": "pre_check",
    "fraud_post_verify": "post_verify",
}


class InMemoryCoreStore:
    """In-memory ``CoreStore`` for fast, isolated FastAPI contract tests."""

    def __init__(self) -> None:
        self.cases: dict[str, CaseResponse] = {}
        self.pipelines: dict[str, PipelineRunResponse] = {}
        self.pipeline_accounts: dict[str, str | None] = {}
        self.pipeline_idempotency: dict[tuple[str | None, str], str] = {}
        self.stage_results: list[tuple[str, str, str | None, StageResultResponse]] = []
        self.approvals: dict[str, ApprovalTaskResponse] = {}
        self.events: list[AuditEventResponse] = []

    def _append(
        self,
        *,
        actor_sub: str,
        account_id: str | None,
        module: str,
        action: str,
        resource_id: str,
        detail: dict[str, Any],
    ) -> None:
        prev_hash = self.events[-1].event_hash if self.events else GENESIS_HASH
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
        self.events.append(
            AuditEventResponse(
                seq=len(self.events) + 1,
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
        )

    async def create_case(
        self,
        *,
        case_id: str,
        actor_sub: str,
        request: CreateCaseRequest,
    ) -> CaseResponse:
        now = datetime.now(UTC)
        case = CaseResponse(
            id=case_id,
            account_id=request.account_id,
            external_ref=request.external_ref,
            input_payload=deepcopy(request.input_payload),
            status="open",
            created_by=actor_sub,
            created_at=now,
            updated_at=now,
            artifacts=[
                ArtifactResponse(
                    id=new_id("art"),
                    case_id=case_id,
                    module=item.module,
                    kind=item.kind,
                    storage_key=item.storage_key,
                    bucket=item.bucket,
                    sha256=item.sha256,
                    mime_type=item.mime_type,
                    byte_size=item.byte_size,
                    position=pos,
                    source_artifact_id=item.source_artifact_id,
                    page=item.page,
                    created_at=now,
                )
                for pos, item in enumerate(request.artifacts)
            ],
        )
        self.cases[case_id] = case
        self._append(
            actor_sub=actor_sub,
            account_id=request.account_id,
            module="core",
            action="case.created",
            resource_id=case_id,
            detail={"artifact_count": len(request.artifacts)},
        )
        return case

    async def get_case(self, case_id: str, *, account: str | None) -> CaseResponse | None:
        case = self.cases.get(case_id)
        if case is None or (account is not None and case.account_id != account):
            return None
        return case

    async def get_artifact(
        self,
        case_id: str,
        artifact_id: str,
        *,
        account: str | None,
    ) -> ArtifactResponse | None:
        case = await self.get_case(case_id, account=account)
        if case is None:
            return None
        return next((a for a in case.artifacts if a.id == artifact_id), None)

    async def list_cases(
        self,
        *,
        account: str | None,
        status: CaseStatus | None = None,
        q: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> CaseListResponse:
        q_lower = q.lower() if q else None
        matched = [
            c
            for c in self.cases.values()
            if (account is None or c.account_id == account)
            and (status is None or c.status == status)
            and (
                q_lower is None
                or q_lower in c.id.lower()
                or (c.external_ref is not None and q_lower in c.external_ref.lower())
            )
        ]
        matched.sort(key=lambda c: (c.created_at, c.id), reverse=True)
        total = len(matched)
        page = matched[offset : offset + limit]

        latest_by_case: dict[str, ApprovalTaskResponse] = {}
        for task in sorted(
            self.approvals.values(),
            key=lambda t: (t.created_at, t.id),
            reverse=True,
        ):
            latest_by_case.setdefault(task.case_id, task)

        items = [
            CaseSummaryOut(
                id=c.id,
                account_id=c.account_id,
                external_ref=c.external_ref,
                status=c.status,
                created_by=c.created_by,
                created_at=c.created_at,
                updated_at=c.updated_at,
                artifact_count=len(c.artifacts),
                approval_id=latest_by_case[c.id].id if c.id in latest_by_case else None,
                approval_status=latest_by_case[c.id].status if c.id in latest_by_case else None,
            )
            for c in page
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
        kind: PipelineKind = "pipeline",
        idempotency_key: str | None = None,
    ) -> PipelineRunResponse:
        _ = dispatch_input
        now = datetime.now(UTC)
        run = PipelineRunResponse(
            id=pipeline_id,
            case_id=case_id,
            kind=kind,
            stages=_STAGES_ADAPTER.validate_python(deepcopy(stages)),
            status="queued",
            hatchet_run_id=None,
            error=None,
            latest_approval_id=None,
            stage_results=[],
            created_at=now,
            finished_at=None,
        )
        self.pipelines[pipeline_id] = run
        self.pipeline_accounts[pipeline_id] = account_id
        if idempotency_key is not None:
            self.pipeline_idempotency[(account_id, idempotency_key)] = pipeline_id
        self._append(
            actor_sub=actor_sub,
            account_id=account_id,
            module="core",
            action="pipeline.started",
            resource_id=pipeline_id,
            detail={"case_id": case_id, "kind": kind, "stage_count": len(stages)},
        )
        return run

    async def find_pipeline_by_idempotency_key(
        self,
        *,
        account: str | None,
        idempotency_key: str,
    ) -> PipelineRunResponse | None:
        pid = self.pipeline_idempotency.get((account, idempotency_key))
        return self.pipelines.get(pid) if pid else None

    async def pending_pipeline_dispatches(self, limit: int) -> list[PipelineTaskInput]:
        _ = limit
        return []

    async def set_pipeline_hatchet_run(
        self,
        *,
        pipeline_id: str,
        hatchet_run_id: str,
    ) -> PipelineRunResponse:
        updated = self.pipelines[pipeline_id].model_copy(update={"hatchet_run_id": hatchet_run_id})
        self.pipelines[pipeline_id] = updated
        return updated

    async def set_pipeline_status(
        self,
        pipeline_id: str,
        status: PipelineStatus,
        *,
        error: str | None = None,
        latest_approval_id: str | None = None,
    ) -> None:
        run = self.pipelines.get(pipeline_id)
        if run is None:
            raise NotFoundError(f"Pipeline {pipeline_id} was not found.")
        if run.finished_at is not None:
            if run.status == status:
                return
            raise ConflictError("Pipeline already reached a terminal state.")
        updates: dict[str, Any] = {"status": status}
        if error is not None:
            updates["error"] = error
        if latest_approval_id is not None:
            updates["latest_approval_id"] = latest_approval_id
        if status in ("done", "rejected", "failed", "cancelled"):
            updates["finished_at"] = datetime.now(UTC)
        self.pipelines[pipeline_id] = run.model_copy(update=updates)

    async def record_stage_result(self, record: PipelineStageRecord) -> StageResultResponse:
        now = datetime.now(UTC)
        res = StageResultResponse(
            id=new_id("stg"),
            stage_index=record.stage_index,
            stage_kind=record.stage_kind,
            status=record.status,
            analysis_id=record.analysis_id,
            risk_score=record.risk_score,
            severity=record.severity,
            requires_four_eyes=record.requires_four_eyes,
            short_circuit_recommended=record.short_circuit_recommended,
            output=deepcopy(record.output),
            created_at=now,
        )
        self.stage_results = [
            entry
            for entry in self.stage_results
            if not (entry[0] == record.pipeline_id and entry[3].stage_index == record.stage_index)
        ]
        self.stage_results.append((record.pipeline_id, record.case_id, record.account_id, res))
        run = self.pipelines.get(record.pipeline_id)
        if run is not None:
            existing = [r for r in run.stage_results if r.stage_index != record.stage_index]
            existing.append(res)
            existing.sort(key=lambda r: r.stage_index)
            self.pipelines[record.pipeline_id] = run.model_copy(update={"stage_results": existing})
        case = self.cases.get(record.case_id)
        if case is not None and record.generated_artifacts:
            known = {a.id for a in case.artifacts}
            new_arts = list(case.artifacts)
            for ref in record.generated_artifacts:
                if ref.artifact_id in known:
                    continue
                known.add(ref.artifact_id)
                new_arts.append(
                    ArtifactResponse(
                        id=ref.artifact_id,
                        case_id=record.case_id,
                        module=ref.module,
                        kind=ref.kind,
                        storage_key=ref.storage_key,
                        bucket=ref.bucket,
                        sha256=ref.sha256,
                        mime_type=ref.mime_type,
                        byte_size=ref.byte_size,
                        position=len(new_arts),
                        source_artifact_id=ref.source_artifact_id,
                        page=ref.page,
                        created_at=now,
                    )
                )
            self.cases[record.case_id] = case.model_copy(update={"artifacts": new_arts})
        return res

    async def cancel_pipeline_run(
        self,
        pipeline_id: str,
        *,
        account: str | None,
        actor_sub: str,
    ) -> PipelineRunResponse:
        run = await self.get_pipeline_run(pipeline_id, account=account)
        if run is None:
            raise NotFoundError(f"Pipeline {pipeline_id} was not found.")
        if run.finished_at is not None:
            if run.status == "cancelled":
                return run
            raise ConflictError("Pipeline already reached a terminal state.")
        updated = run.model_copy(update={"status": "cancelled", "finished_at": datetime.now(UTC)})
        self.pipelines[pipeline_id] = updated
        self._append(
            actor_sub=actor_sub,
            account_id=self.pipeline_accounts.get(pipeline_id),
            module="core",
            action="pipeline.cancelled",
            resource_id=pipeline_id,
            detail={"case_id": run.case_id},
        )
        return updated

    async def get_pipeline_run(
        self,
        pipeline_id: str,
        *,
        account: str | None,
    ) -> PipelineRunResponse | None:
        run = self.pipelines.get(pipeline_id)
        if run is None:
            return None
        case = self.cases.get(run.case_id)
        if account is not None and (case is None or case.account_id != account):
            return None
        return run

    async def list_case_pipelines(
        self,
        case_id: str,
        *,
        account: str | None,
    ) -> list[PipelineRunResponse]:
        case = await self.get_case(case_id, account=account)
        if case is None:
            return []
        matched = [run for run in self.pipelines.values() if run.case_id == case_id]
        matched.sort(key=lambda r: (r.created_at, r.id), reverse=True)
        return matched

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
        q_lower = q.lower() if q else None
        facet_rows: list[tuple[str, str, StageResultResponse]] = []
        for pid, cid, acc, res in self.stage_results:
            if res.stage_kind not in _FRAUD_STAGE_KINDS:
                continue
            if account is not None and acc != account:
                continue
            if q_lower:
                filenames = " ".join(str(n) for n in (res.output.get("source_filenames") or []))
                haystack = f"{res.analysis_id or ''} {cid} {pid} {filenames}".lower()
                if q_lower not in haystack:
                    continue
            facet_rows.append((pid, cid, res))

        counts_by_severity: dict[FraudSeverity, int] = dict.fromkeys(SEVERITY_KEYS, 0)
        requires_four_eyes_count = 0
        for _pid, _cid, res in facet_rows:
            sev = res.severity or "clean"
            counts_by_severity[sev] = counts_by_severity.get(sev, 0) + 1
            if res.requires_four_eyes:
                requires_four_eyes_count += 1

        filtered = [
            (pid, cid, res)
            for pid, cid, res in facet_rows
            if (severity is None or (res.severity or "clean") == severity)
            and (requires_four_eyes is None or res.requires_four_eyes is requires_four_eyes)
        ]
        filtered.sort(key=lambda row: (row[2].created_at, row[2].id), reverse=True)
        page = filtered[offset : offset + limit]
        items = [
            FraudAnalysisSummary(
                id=res.analysis_id or res.id,
                case_id=cid,
                pipeline_id=pid,
                mode=_STAGE_KIND_TO_MODE.get(res.stage_kind, "standalone"),
                created_at=res.created_at,
                source_filenames=list(res.output.get("source_filenames") or []),
                risk_score=int(res.risk_score or 0),
                severity=res.severity or "clean",
                findings_count=len(res.output.get("findings") or []),
                short_circuit_recommended=res.short_circuit_recommended,
                requires_four_eyes=res.requires_four_eyes,
                artifact_count=len(res.output.get("generated_artifacts") or []),
                document_type=str(res.output.get("document_type") or "generic"),
                policy_version=res.output.get("policy_version"),
                decision_band=res.output.get("decision_band"),
                score_breakdown=res.output.get("score_breakdown"),
            )
            for pid, cid, res in page
        ]
        return FraudAnalysisListResponse(
            items=items,
            total=len(filtered),
            counts_by_severity=counts_by_severity,
            requires_four_eyes_count=requires_four_eyes_count,
        )

    async def get_fraud_analysis(
        self,
        analysis_id: str,
        *,
        account: str | None,
    ) -> FraudAnalysisDetail | None:
        matches = [
            (pid, cid, acc, res)
            for pid, cid, acc, res in self.stage_results
            if res.stage_kind in _FRAUD_STAGE_KINDS
            and (account is None or acc == account)
            and analysis_id in {res.analysis_id, pid, res.id}
        ]
        if not matches:
            return None
        matches.sort(key=lambda row: row[3].stage_index, reverse=True)
        pid, cid, acc, res = matches[0]
        out = res.output
        return FraudAnalysisDetail(
            id=res.analysis_id or res.id,
            case_id=cid,
            pipeline_id=pid,
            account_id=acc,
            mode=_STAGE_KIND_TO_MODE.get(res.stage_kind, "standalone"),
            risk_score=int(res.risk_score or 0),
            severity=res.severity or "clean",
            short_circuit_recommended=res.short_circuit_recommended,
            requires_four_eyes=res.requires_four_eyes,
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
            created_at=res.created_at,
        )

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
        task = ApprovalTaskResponse(
            id=approval_id,
            case_id=case_id,
            stage_name=stage_name,
            status="waiting_maker",
            payload_snapshot=deepcopy(payload_snapshot),
            payload_sha256=payload_sha256,
            maker_sub=None,
            maker_note="",
            maker_decided_at=None,
            checker_sub=None,
            checker_note="",
            checker_decided_at=None,
            created_at=now,
            updated_at=now,
            overrides=[],
        )
        self.approvals[approval_id] = task
        self._append(
            actor_sub=actor_sub,
            account_id=account_id,
            module="core",
            action="approval.created",
            resource_id=approval_id,
            detail={"case_id": case_id, "payload_sha256": payload_sha256},
        )
        return task

    async def get_approval(self, approval_id: str) -> ApprovalTaskResponse | None:
        return self.approvals.get(approval_id)

    async def list_approvals(
        self,
        *,
        account: str | None,
        status: ApprovalStatus | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> ApprovalListResponse:
        matched: list[ApprovalTaskResponse] = []
        for task in self.approvals.values():
            if status is not None and task.status != status:
                continue
            if account is not None:
                case = self.cases.get(task.case_id)
                if case is None or case.account_id != account:
                    continue
            matched.append(task)
        matched.sort(key=lambda t: (t.created_at, t.id), reverse=True)
        return ApprovalListResponse(
            items=matched[offset : offset + limit],
            total=len(matched),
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
        now = datetime.now(UTC)
        existing = self.approvals[approval_id]
        new_overrides = [
            FieldOverrideResponse(
                id=new_id("ov"),
                case_id=existing.case_id,
                approval_task_id=approval_id,
                field_path=item.field_path,
                before_value=before_val,
                after_value=item.after_value,
                actor_sub=maker_sub,
                reason=item.reason,
                created_at=now,
            )
            for item, before_val in overrides
        ]
        updated = existing.model_copy(
            update={
                "status": next_status,
                "payload_snapshot": deepcopy(updated_snapshot),
                "payload_sha256": payload_sha256,
                "maker_sub": maker_sub,
                "maker_note": note,
                "maker_decided_at": now,
                "checker_sub": None,
                "checker_note": "",
                "checker_decided_at": None,
                "updated_at": now,
                "overrides": [*existing.overrides, *new_overrides],
            }
        )
        self.approvals[approval_id] = updated
        case = self.cases[existing.case_id]
        self.cases[existing.case_id] = case.model_copy(
            update={"status": case_status, "updated_at": now}
        )
        self._append(
            actor_sub=maker_sub,
            account_id=account_id,
            module="core",
            action="approval.maker_submitted",
            resource_id=approval_id,
            detail={
                "case_id": existing.case_id,
                "override_count": len(overrides),
                "payload_sha256": payload_sha256,
            },
        )
        return updated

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
        now = datetime.now(UTC)
        existing = self.approvals[approval_id]
        updated = existing.model_copy(
            update={
                "status": next_status,
                "checker_sub": checker_sub,
                "checker_note": note,
                "checker_decided_at": now,
                "updated_at": now,
            }
        )
        self.approvals[approval_id] = updated
        case = self.cases[existing.case_id]
        self.cases[existing.case_id] = case.model_copy(
            update={"status": case_status, "updated_at": now}
        )
        self._append(
            actor_sub=checker_sub,
            account_id=account_id,
            module="core",
            action="approval.checker_decided",
            resource_id=approval_id,
            detail={
                "case_id": existing.case_id,
                "decision": decision,
                "payload_sha256": existing.payload_sha256,
            },
        )
        return updated

    async def list_audit_events(
        self,
        *,
        account_id: str | None = None,
        case_id: str | None = None,
        after_seq: int = 0,
        limit: int = 200,
    ) -> list[AuditEventResponse]:
        items = [
            e
            for e in self.events
            if e.seq > after_seq and (account_id is None or e.account_id == account_id)
        ]
        if case_id is not None:
            items = [
                e for e in items if e.resource_id == case_id or e.detail.get("case_id") == case_id
            ]
        return items[:limit]

    async def get_platform_counts(self, *, account: str | None) -> PlatformCounts:
        scoped_cases = [
            c for c in self.cases.values() if account is None or c.account_id == account
        ]
        scoped_case_ids = {c.id for c in scoped_cases}
        scoped_approvals = [
            t for t in self.approvals.values() if account is None or t.case_id in scoped_case_ids
        ]
        scoped_events = [e for e in self.events if account is None or e.account_id == account]
        return PlatformCounts(
            total_cases=len(scoped_cases),
            pending_maker=sum(1 for t in scoped_approvals if t.status == "waiting_maker"),
            waiting_checker=sum(1 for t in scoped_approvals if t.status == "waiting_checker"),
            approved=sum(1 for t in scoped_approvals if t.status == "approved"),
            rejected=sum(1 for t in scoped_approvals if t.status == "rejected"),
            returned_to_maker=sum(1 for t in scoped_approvals if t.status == "returned_to_maker"),
            audit_events_total=len(scoped_events),
        )


class FakeHatchetGateway:
    """Captures emitted approval events, dispatched pipelines, and cancellations."""

    def __init__(self) -> None:
        self.events: list[FourEyesApprovalEvent] = []
        self.dispatched: list[PipelineTaskInput] = []
        self.cancelled: list[str] = []

    async def publish_approval_decision(self, event: FourEyesApprovalEvent) -> None:
        self.events.append(event)

    async def dispatch_pipeline(self, task_input: PipelineTaskInput) -> str | None:
        self.dispatched.append(task_input)
        return f"hatchet-{len(self.dispatched)}"

    async def cancel_pipeline(self, hatchet_run_id: str) -> None:
        self.cancelled.append(hatchet_run_id)


class InMemoryCaseStorage:
    """In-memory ``CaseArtifactStorage`` test double."""

    def __init__(self, *, bucket: str = "audit-documents") -> None:
        self.bucket = bucket
        self.objects: dict[tuple[str, str], tuple[bytes, str]] = {}
        self.deleted_keys: list[str] = []

    async def put(self, key: str, data: bytes, mime_type: str) -> str:
        self.objects[(self.bucket, key)] = (data, mime_type)
        return self.bucket

    async def get(
        self,
        key: str,
        *,
        bucket: str | None = None,
        max_bytes: int | None = None,
    ) -> bytes:
        target_bucket = bucket or self.bucket
        data, _ = self.objects[(target_bucket, key)]
        if max_bytes is not None and len(data) > max_bytes:
            raise ValueError("Artifact exceeds the read limit.")
        return data

    async def delete(self, key: str) -> None:
        self.deleted_keys.append(key)
        self.objects.pop((self.bucket, key), None)


class StaticEntitlementProvider:
    """Offline Ed25519 entitlement provider backed by a test keypair."""

    def __init__(self, modules: tuple[ModuleId, ...] = ("idp", "fraud")) -> None:
        key = Ed25519PrivateKey.generate()
        private_pem = key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode()
        self.public_pem = (
            key.public_key()
            .public_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            .decode()
        )
        now = datetime.now(UTC)
        self.token = sign_license_token(
            LicenseClaims(
                customer_id="bank-atlas",
                modules=modules,
                issued_at=now - timedelta(hours=1),
                expires_at=now + timedelta(days=90),
            ),
            private_pem,
        )

    def current(self) -> EntitlementState:
        return verify_license_token(self.token, self.public_pem)


@pytest.fixture
def core_store() -> InMemoryCoreStore:
    return InMemoryCoreStore()


@pytest.fixture
def core_gateway() -> FakeHatchetGateway:
    return FakeHatchetGateway()


@pytest.fixture
def core_storage() -> InMemoryCaseStorage:
    return InMemoryCaseStorage()


@pytest.fixture
def entitlement_factory() -> Callable[[tuple[ModuleId, ...]], StaticEntitlementProvider]:
    def _build(modules: tuple[ModuleId, ...] = ("idp", "fraud")) -> StaticEntitlementProvider:
        return StaticEntitlementProvider(modules=modules)

    return _build
