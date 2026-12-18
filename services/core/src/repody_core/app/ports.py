"""Protocol ports for persistence, durable orchestration, and child stage execution."""

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Any, Protocol

from repody_common.contracts import (
    FourEyesApprovalEvent,
    FourEyesDecision,
    FraudInspectFileInput,
    FraudInspectFileOutput,
    FraudSeverity,
    IdpExtractDocumentInput,
    IdpExtractDocumentOutput,
)
from repody_core.domain.identity import CoreUser
from repody_core.domain.submission import SubmissionIdentity
from repody_core.schemas.access import AccessRequestInput, AccessRequestView, AccessStatus
from repody_core.schemas.approvals import (
    ApprovalListResponse,
    ApprovalStatus,
    ApprovalTaskResponse,
    FieldOverrideInput,
)
from repody_core.schemas.audit import AuditEventResponse, PersonResponse, PlatformCounts
from repody_core.schemas.cases import (
    ArtifactCreate,
    ArtifactResponse,
    CaseListResponse,
    CaseResponse,
    CaseStatus,
    CaseValues,
    CreateCaseRequest,
    PipelineStatus,
    RunErrorCode,
    SimilarCase,
)
from repody_core.schemas.credits import AccountUsage, CreditGrant, CreditGrantRequest
from repody_core.schemas.fraud import FraudAnalysisDetail, FraudAnalysisListResponse
from repody_core.schemas.pipelines import (
    FinalizeIdpStageOutput,
    PipelineApprovalRequest,
    PipelineKind,
    PipelineRunResponse,
    PipelineStageRecord,
    PipelineTaskInput,
    SplitChildPlan,
    StageResultResponse,
)
from repody_core.schemas.tenants import MemberAuditAction
from repody_core.schemas.workflows import (
    UpdateWorkflowDraft,
    WorkflowDraft,
    WorkflowResponse,
    WorkflowSummary,
    WorkflowVersionResponse,
    WorkflowVersionSummary,
)
from repody_rules import RuleResult


class WorkflowStore(Protocol):
    async def create_workflow(
        self, draft: WorkflowDraft, *, account: str | None, actor_sub: str
    ) -> WorkflowResponse: ...

    async def get_workflow(self, workflow_id: str, *, account: str | None) -> WorkflowResponse: ...

    async def list_workflows(
        self,
        *,
        account: str | None,
        limit: int,
        offset: int,
        published_only: bool = False,
        for_new_case: bool = False,
    ) -> list[WorkflowSummary]: ...

    async def archive_workflow(
        self, workflow_id: str, *, account: str | None, actor_sub: str
    ) -> None: ...

    async def update_workflow(
        self, workflow_id: str, draft: UpdateWorkflowDraft, *, account: str | None, actor_sub: str
    ) -> WorkflowResponse: ...

    async def publish_workflow(
        self, workflow_id: str, *, expected_revision: int, account: str | None, actor_sub: str
    ) -> WorkflowVersionResponse: ...

    async def list_workflow_versions(
        self, workflow_id: str, *, account: str | None, limit: int, offset: int
    ) -> list[WorkflowVersionSummary]: ...

    async def get_workflow_version(
        self,
        workflow_id: str,
        *,
        version: int | None,
        account: str | None,
        include_archived: bool = False,
    ) -> WorkflowVersionResponse: ...


class CreditStore(Protocol):
    async def grant_credits(
        self, grant: CreditGrantRequest, *, request_key: str, actor_sub: str
    ) -> CreditGrant: ...

    async def list_credit_usage(
        self, *, account_id: str | None, include_all: bool, limit: int, offset: int
    ) -> list[AccountUsage]: ...


class ApprovalReader(Protocol):
    async def get_approval(self, approval_id: str) -> ApprovalTaskResponse | None: ...

    async def latest_case_approval(self, case_id: str) -> ApprovalTaskResponse | None: ...


class ApprovalCheckpointStore(ApprovalReader, Protocol):
    """Atomic opening and read-only resumption of a pipeline review."""

    async def open_pipeline_approval(
        self, request: PipelineApprovalRequest, *, payload_sha256: str
    ) -> ApprovalTaskResponse | None: ...


class ApprovalStore(ApprovalReader, Protocol):
    """Manual reviews and case lookup."""

    async def get_case(self, case_id: str, *, account: str | None) -> CaseResponse | None: ...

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
    ) -> ApprovalTaskResponse: ...


class CaseDeletionStore(Protocol):
    async def delete_case(self, case_id: str, *, account: str | None, actor_sub: str) -> None: ...


class SubmissionLookup(Protocol):
    async def find_pipeline_by_idempotency_key(
        self,
        *,
        kind: PipelineKind,
        account: str | None,
        submission: SubmissionIdentity,
    ) -> PipelineRunResponse | None: ...


class CoreStore(
    CreditStore, WorkflowStore, ApprovalStore, CaseDeletionStore, SubmissionLookup, Protocol
):
    async def consume_access_request_quota(
        self, *, network_key: str, hourly_limit: int
    ) -> int | None: ...

    async def record_access_request(self, body: AccessRequestInput) -> None: ...

    async def list_access_requests(
        self, *, status: AccessStatus | None, limit: int, offset: int
    ) -> list[AccessRequestView]: ...

    async def claim_access_request_for_approval(
        self, request_id: str, *, lease_seconds: int = 120
    ) -> tuple[AccessRequestView, str]: ...

    async def release_access_request_claim(
        self, request_id: str, *, lease_token: str | None = None
    ) -> None: ...

    async def approve_access_request(
        self,
        request_id: str,
        *,
        account_id: str,
        actor_sub: str,
        user_id: str,
        credits: int,
        invited: bool,
        lease_token: str | None = None,
    ) -> AccessRequestView: ...

    async def decline_access_request(
        self, request_id: str, *, actor_sub: str, note: str
    ) -> AccessRequestView: ...

    """Persistence port for ``repody_core`` cases, pipelines, approvals, and audit chain."""

    async def find_case_submission(
        self, *, account: str | None, actor_sub: str, submission: SubmissionIdentity
    ) -> CaseResponse | None: ...

    async def create_case(
        self,
        *,
        case_id: str,
        actor_sub: str,
        request: CreateCaseRequest,
        submission: SubmissionIdentity | None = None,
        commit: bool = True,
        record_audit: bool = True,
    ) -> CaseResponse: ...

    async def change_documents(
        self,
        case_id: str,
        *,
        actor_sub: str,
        replacements: dict[str, ArtifactCreate],
        added: list[ArtifactCreate],
    ) -> tuple[dict[str, str], list[str]]: ...

    async def get_artifact(
        self,
        case_id: str,
        artifact_id: str,
        *,
        account: str | None,
    ) -> ArtifactResponse | None: ...

    async def list_cases(
        self,
        *,
        account: str | None,
        statuses: Sequence[CaseStatus] = (),
        q: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> CaseListResponse: ...

    async def similar_cases(
        self, case_id: str, *, account: str | None, limit: int
    ) -> list[SimilarCase]: ...

    async def case_values(
        self,
        *,
        account: str | None,
        statuses: Sequence[CaseStatus],
        q: str | None,
        after: tuple[datetime, str] | None,
        limit: int,
    ) -> list[CaseValues]: ...

    async def record_case_export(
        self, *, account: str | None, actor_sub: str, cases: int
    ) -> None: ...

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
    ) -> PipelineRunResponse: ...

    async def pending_pipeline_dispatches(self, limit: int) -> list[tuple[str, dict[str, Any]]]: ...

    async def record_dispatch_failure(self, pipeline_id: str, *, max_attempts: int) -> int: ...

    async def set_pipeline_hatchet_run(
        self,
        *,
        pipeline_id: str,
        hatchet_run_id: str,
    ) -> PipelineRunResponse: ...

    async def set_pipeline_status(
        self,
        pipeline_id: str,
        status: PipelineStatus,
        *,
        hatchet_run_id: str | None = None,
        error: str | None = None,
        error_code: RunErrorCode | None = None,
        latest_approval_id: str | None = None,
    ) -> None: ...

    async def record_stage_result(
        self,
        record: PipelineStageRecord,
    ) -> StageResultResponse: ...

    async def commit_idp_split(
        self,
        *,
        record: PipelineStageRecord,
        summary: FinalizeIdpStageOutput,
        children: list[SplitChildPlan],
        actor_sub: str,
        fraud_hourly_limit: int = 0,
    ) -> tuple[FinalizeIdpStageOutput, bool]: ...

    async def cancel_pipeline_run(
        self,
        pipeline_id: str,
        *,
        account: str | None,
        actor_sub: str,
        can_check: bool = True,
    ) -> PipelineRunResponse: ...

    async def get_pipeline_run(
        self,
        pipeline_id: str,
        *,
        account: str | None,
    ) -> PipelineRunResponse | None: ...

    async def list_case_pipelines(
        self,
        case_id: str,
        *,
        account: str | None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[PipelineRunResponse]: ...

    async def fraud_retry_after(self, *, account: str, limit: int) -> int | None: ...

    async def list_fraud_analyses(
        self,
        *,
        account: str | None,
        severity: FraudSeverity | None = None,
        q: str | None = None,
        requires_four_eyes: bool | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> FraudAnalysisListResponse: ...

    async def get_fraud_analysis(
        self,
        analysis_id: str,
        *,
        account: str | None,
    ) -> FraudAnalysisDetail | None: ...

    async def list_approvals(
        self,
        *,
        account: str | None,
        status: ApprovalStatus | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> ApprovalListResponse: ...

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
    ) -> ApprovalTaskResponse: ...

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
    ) -> ApprovalTaskResponse: ...

    async def pending_decision_events(self, limit: int) -> list[FourEyesApprovalEvent]: ...

    async def mark_decision_event_pushed(self, approval_id: str, decided_at: datetime) -> None: ...

    async def remember_person(self, *, subject: str, account: str | None, name: str) -> None: ...

    async def list_people(self, *, account: str | None) -> list[PersonResponse]: ...

    async def list_audit_events(
        self,
        *,
        account_id: str | None = None,
        case_id: str | None = None,
        after_seq: int = 0,
        limit: int = 200,
        administrative: bool = False,
    ) -> list[AuditEventResponse]: ...

    async def get_platform_counts(self, *, account: str | None) -> PlatformCounts: ...

    async def audit_tenant_provisioning(
        self, *, actor_sub: str, account_id: str, group_id: str, created: bool
    ) -> None: ...

    def read_only_snapshot(self) -> AbstractAsyncContextManager[None]: ...

    async def acquire_tenant_member_lease(
        self, user_id: str, *, lease_seconds: int = 30
    ) -> str: ...

    async def release_tenant_member_lease(
        self, user_id: str, *, lease_token: str | None = None
    ) -> None: ...

    async def audit_tenant_member_change(
        self,
        *,
        actor_sub: str,
        account_id: str,
        user_id: str,
        action: MemberAuditAction,
        detail: dict[str, str | bool],
    ) -> None: ...


class EventPublisher(Protocol):
    """Port for notifying the Hatchet durable orchestrator of external decisions."""

    async def publish_approval_decision(self, event: FourEyesApprovalEvent) -> None: ...


class CaseArtifactStorage(Protocol):
    """Read and write immutable source and module artifacts for the Case registry."""

    async def put(self, key: str, data: bytes, mime_type: str) -> str: ...

    async def get(
        self,
        key: str,
        *,
        bucket: str | None = None,
        max_bytes: int | None = None,
    ) -> bytes: ...

    async def delete(self, key: str) -> None: ...


class PipelineDispatcher(Protocol):
    """Port for queuing and cancelling durable pipeline executions on ``pool=core``."""

    async def dispatch_pipeline(self, task_input: PipelineTaskInput) -> str | None: ...

    async def cancel_pipeline(self, hatchet_run_id: str) -> None: ...


class StageInvoker(Protocol):
    """Port for invoking module tasks (IDP, Fraud Shield) from Core's orchestrator."""

    async def extract_documents(
        self, documents: list[IdpExtractDocumentInput], *, stage_id: str
    ) -> list[IdpExtractDocumentOutput]: ...

    async def inspect_files(
        self, files: list[FraudInspectFileInput], *, stage_id: str
    ) -> list[FraudInspectFileOutput]: ...


class TokenVerifier(Protocol):
    """Port verifying bearer access tokens into domain identities."""

    def verify(self, token: str) -> CoreUser | None: ...


class HealthProbe(Protocol):
    """Port checking Core's runtime dependencies without exposing infra clients to API routes."""

    async def check_database(self, *, timeout_seconds: float) -> bool: ...

    async def check_storage(self, *, timeout_seconds: float) -> bool: ...

    async def check_hatchet(self, *, timeout_seconds: float) -> bool: ...
