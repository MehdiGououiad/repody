"""SQLAlchemy 2.1 composed repository facade implementing ``CoreStore``."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from repody_core.app.ports import ApprovalCheckpointStore
from repody_core.infra.repos.access import AccessRepo
from repody_core.infra.repos.approvals import ApprovalsRepo
from repody_core.infra.repos.audit import AuditRepo
from repody_core.infra.repos.cases import CasesRepo
from repody_core.infra.repos.credits import CreditsRepo
from repody_core.infra.repos.fraud_reads import FraudAnalysesRepo
from repody_core.infra.repos.people import PeopleRepo
from repody_core.infra.repos.pipelines import PipelinesRepo
from repody_core.infra.repos.workflows import WorkflowsRepo


class SqlCoreStore(ApprovalCheckpointStore):
    """Postgres-backed ``CoreStore`` built by explicit repository composition (no mixin diamond)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self.audit = AuditRepo(session)
        self.credits = CreditsRepo(session, self.audit)
        self.cases = CasesRepo(session, self.audit)
        self.approvals = ApprovalsRepo(session, self.audit)
        self.pipelines = PipelinesRepo(session, self.audit, self.credits, self.approvals)
        self.fraud_reads = FraudAnalysesRepo(session)
        self.workflows = WorkflowsRepo(session, self.audit)
        self.people = PeopleRepo(session)
        self.access = AccessRepo(session, self.audit, self.credits)

        # Bind focused aggregate methods directly onto the facade without MRO diamond inheritance.
        self.consume_access_request_quota = self.access.consume_access_request_quota
        self.record_access_request = self.access.record_access_request
        self.list_access_requests = self.access.list_access_requests
        self.claim_access_request_for_approval = self.access.claim_access_request_for_approval
        self.release_access_request_claim = self.access.release_access_request_claim
        self.approve_access_request = self.access.approve_access_request
        self.decline_access_request = self.access.decline_access_request
        self.prune_access_requests = self.access.prune_access_requests

        self.create_case = self.cases.create_case
        self.change_documents = self.cases.change_documents
        self.find_case_submission = self.cases.find_case_submission
        self.get_case = self.cases.get_case
        self.delete_case = self.cases.delete_case
        self.get_artifact = self.cases.get_artifact
        self.list_cases = self.cases.list_cases
        self.similar_cases = self.cases.similar_cases
        self.case_values = self.cases.case_values
        self.record_case_export = self.cases.record_case_export

        self.create_pipeline_run = self.pipelines.create_pipeline_run
        self.find_pipeline_by_idempotency_key = self.pipelines.find_pipeline_by_idempotency_key
        self.pending_pipeline_dispatches = self.pipelines.pending_pipeline_dispatches
        self.record_dispatch_failure = self.pipelines.record_dispatch_failure
        self.set_pipeline_hatchet_run = self.pipelines.set_pipeline_hatchet_run
        self.set_pipeline_status = self.pipelines.set_pipeline_status
        self.record_stage_result = self.pipelines.record_stage_result
        self.commit_idp_split = self.pipelines.commit_idp_split
        self.cancel_pipeline_run = self.pipelines.cancel_pipeline_run
        self.get_pipeline_run = self.pipelines.get_pipeline_run
        self.list_case_pipelines = self.pipelines.list_case_pipelines
        self.fraud_retry_after = self.pipelines.fraud_retry_after
        self.list_fraud_analyses = self.fraud_reads.list_fraud_analyses
        self.get_fraud_analysis = self.fraud_reads.get_fraud_analysis

        self.begin_credit_stage = self.credits.begin_credit_stage
        self.grant_credits = self.credits.grant_credits
        self.list_credit_usage = self.credits.list_credit_usage

        self.create_approval = self.approvals.create_approval
        self.open_pipeline_approval = self.pipelines.open_pipeline_approval
        self.get_approval = self.approvals.get_approval
        self.latest_case_approval = self.approvals.latest_case_approval
        self.list_approvals = self.approvals.list_approvals
        self.apply_maker_review = self.approvals.apply_maker_review
        self.apply_checker_decision = self.approvals.apply_checker_decision
        self.pending_decision_events = self.approvals.pending_decision_events
        self.mark_decision_event_pushed = self.approvals.mark_decision_event_pushed

        self.create_workflow = self.workflows.create_workflow
        self.get_workflow = self.workflows.get_workflow
        self.list_workflows = self.workflows.list_workflows
        self.archive_workflow = self.workflows.archive_workflow
        self.update_workflow = self.workflows.update_workflow
        self.publish_workflow = self.workflows.publish_workflow
        self.list_workflow_versions = self.workflows.list_workflow_versions
        self.get_workflow_version = self.workflows.get_workflow_version

        self.remember_person = self.people.remember_person
        self.list_people = self.people.list_people

        self.list_audit_events = self.audit.list_audit_events
        self.get_platform_counts = self.audit.get_platform_counts
        self.anchor_audit_checkpoints = self.audit.anchor_audit_checkpoints
        self.audit_tenant_provisioning = self.audit.audit_tenant_provisioning
        self.acquire_tenant_member_lease = self.audit.acquire_tenant_member_lease
        self.release_tenant_member_lease = self.audit.release_tenant_member_lease
        self.audit_tenant_member_change = self.audit.audit_tenant_member_change

    async def ping(self) -> None:
        """Verify database connectivity without leaking SQLAlchemy into API routes."""
        await self._session.execute(text("SELECT 1"))

    @asynccontextmanager
    async def read_only_snapshot(self) -> AsyncGenerator[None]:
        """Run multi-batch reads inside a consistent ``REPEATABLE READ READ ONLY`` snapshot."""
        if self._session.in_transaction():
            await self._session.rollback()
        await self._session.connection(
            execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}
        )
        try:
            yield
        finally:
            await self._session.rollback()
