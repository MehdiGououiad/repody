"""Typed multi-module pipeline schemas and Hatchet orchestration inputs."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from repody_common.contracts import (
    ArtifactRef,
    CaseRef,
    FraudSeverity,
    IdpDocumentContext,
    IdpExtractDocumentOutput,
)
from repody_common.document_templates import DocumentDef
from repody_core.schemas.approvals import ApprovalStatus
from repody_core.schemas.cases import PipelineStatus
from repody_rules import Rule

PipelineKind = Literal["pipeline", "fraud_scan"]


class RetiredIdpStage(BaseModel):
    """Historical IDP stage stored by older Core versions."""

    kind: Literal["idp"] = "idp"
    workflow_id: str = Field(min_length=1)


class IdpDocumentAssignment(BaseModel):
    """Explicitly assign a source on this case to an extraction template."""

    artifact_id: str = Field(min_length=1, max_length=128)
    template: DocumentDef

    @model_validator(mode="after")
    def extraction_requested(self) -> Self:
        if not self.template.wants_extraction:
            raise ValueError("The template must request fields or Markdown.")
        return self


class IdpExtractionStage(BaseModel):
    """The explicit extraction inputs saved and sent to the durable pipeline."""

    # A worker still on this stage version must reject policy fields it cannot apply.
    model_config = ConfigDict(extra="forbid")

    documents: list[IdpDocumentAssignment] = Field(min_length=1, max_length=20)
    rules: list[Rule] = Field(default_factory=list, max_length=200)
    locale: str | None = Field(default=None, max_length=35)
    timezone: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def unique_sources(self) -> Self:
        if len({entry.artifact_id for entry in self.documents}) != len(self.documents):
            raise ValueError("Assign each source document only once per stage.")
        return self


class IdpDocumentsStage(IdpExtractionStage):
    kind: Literal["idp_documents"] = "idp_documents"


class PublishedWorkflowStage(IdpExtractionStage):
    """Server-resolved snapshot of a published document workflow."""

    kind: Literal["published_idp_workflow"] = "published_idp_workflow"
    workflow_id: str
    workflow_version: int = Field(ge=1)


class WorkflowSourceAssignment(BaseModel):
    artifact_id: str = Field(min_length=1, max_length=128)
    template_id: str = Field(min_length=1, max_length=64)


class IdpWorkflowStageRequest(BaseModel):
    """Start the selected version of a saved workflow with explicit source assignments."""

    kind: Literal["idp_workflow"] = "idp_workflow"
    workflow_id: str = Field(min_length=1, max_length=64)
    workflow_version: int | None = Field(default=None, ge=1)
    documents: list[WorkflowSourceAssignment] = Field(min_length=1, max_length=20)


class FraudPreCheckStage(BaseModel):
    """Run deterministic pre-extraction Fraud Shield checks."""

    kind: Literal["fraud_pre_check"] = "fraud_pre_check"
    short_circuit_on_critical: bool = True
    document_type: str = Field(default="generic", max_length=80)


class FraudPostVerifyStage(BaseModel):
    """Run post-extraction Fraud Shield logic and visual localization."""

    kind: Literal["fraud_post_verify"] = "fraud_post_verify"
    document_type: str = Field(default="generic", max_length=80)


class FraudScanStage(BaseModel):
    """Run a single-pass full Tier 1-3 Fraud Shield scan."""

    kind: Literal["fraud_scan"] = "fraud_scan"
    document_type: str = Field(default="generic", max_length=80)
    locale: str | None = Field(default=None, max_length=35)


class FourEyesGateStage(BaseModel):
    """Pause the durable pipeline until Checker approval resolves."""

    kind: Literal["four_eyes_gate"] = "four_eyes_gate"
    approval_id: str | None = None
    stage_name: str = "four_eyes_gate"


PipelineStage = Annotated[
    IdpDocumentsStage
    | PublishedWorkflowStage
    | FraudPreCheckStage
    | FraudPostVerifyStage
    | FraudScanStage
    | FourEyesGateStage,
    Field(discriminator="kind"),
]


RecordedPipelineStage = Annotated[RetiredIdpStage | PipelineStage, Field(discriminator="kind")]


RequestedPipelineStage = Annotated[
    IdpDocumentsStage
    | IdpWorkflowStageRequest
    | FraudPreCheckStage
    | FraudPostVerifyStage
    | FraudScanStage
    | FourEyesGateStage,
    Field(discriminator="kind"),
]


class StartPipelineRequest(BaseModel):
    """Start a durable multi-module pipeline for an existing case."""

    # A pipeline chains a few agents; more stages than this is a malformed request.
    stages: list[RequestedPipelineStage] = Field(min_length=1, max_length=20)


class StageResultResponse(BaseModel):
    """Persisted output of one completed pipeline stage."""

    id: str
    stage_index: int
    stage_kind: str
    status: str
    analysis_id: str | None = None
    risk_score: int | None = None
    severity: FraudSeverity | None = None
    requires_four_eyes: bool = False
    short_circuit_recommended: bool = False
    output: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class PipelineRunResponse(BaseModel):
    """Persisted pipeline execution state."""

    id: str
    case_id: str
    kind: PipelineKind = "pipeline"
    stages: list[RecordedPipelineStage]
    status: PipelineStatus
    hatchet_run_id: str | None
    error: str | None = None
    latest_approval_id: str | None = None
    stage_results: list[StageResultResponse] = Field(default_factory=list)
    created_at: datetime
    finished_at: datetime | None


class PipelineTaskInput(BaseModel):
    """Input payload for the durable ``pipeline-execute`` Hatchet workflow."""

    pipeline_run_id: str | None = None
    case: CaseRef
    stages: list[PipelineStage] = Field(default_factory=list)
    approval_id: str | None = None
    idp_page_limit: int | None = Field(default=None, ge=1, le=200)


class ExtractionCreditStart(BaseModel):
    pipeline_id: str
    stage_index: int = Field(ge=0)


class PipelineApprovalRequest(BaseModel):
    """Resolve the recorded approval for a single pipeline checkpoint."""

    approval_id: str
    case_id: str
    stage_name: str | None = None
    initial_payload: dict[str, Any] | None = None


class PipelineApprovalState(BaseModel):
    """Checkpointed result from Core's authoritative approval store."""

    status: ApprovalStatus | Literal["invalid", "timed_out"]
    payload_snapshot: dict[str, Any] | None = None
    checker_decided_at: datetime | None = None


class PipelineStatusUpdate(BaseModel):
    pipeline_id: str
    status: PipelineStatus
    hatchet_run_id: str | None = None
    error: str | None = None
    latest_approval_id: str | None = None


class PipelineStatusReceipt(BaseModel):
    # Existing durable runs may replay a successful status write with an empty output.
    accepted: bool = True


class PipelineStageRecord(BaseModel):
    """Checkpointed stage output persisted by Core during pipeline execution."""

    pipeline_id: str
    case_id: str
    account_id: str | None = None
    stage_index: int
    stage_kind: str
    status: str = "completed"
    analysis_id: str | None = None
    risk_score: int | None = None
    severity: FraudSeverity | None = None
    requires_four_eyes: bool = False
    short_circuit_recommended: bool = False
    output: dict[str, Any] = Field(default_factory=dict)
    generated_artifacts: list[ArtifactRef] = Field(default_factory=list)
    # Older Core workers did not meter their stage receipts.
    metered_pages: int = Field(default=0, ge=0, le=2**31 - 1)


class FinalizeIdpStageInput(BaseModel):
    """Non-durable child task input to read IDP reports, run rules, and persist the stage."""

    pipeline_id: str
    case_id: str
    account_id: str | None = None
    stage_index: int = Field(ge=0)
    stage: IdpDocumentsStage | PublishedWorkflowStage
    extraction_results: list[IdpExtractDocumentOutput]
    carry_fields: bool = False


class FinalizeIdpStageOutput(BaseModel):
    """Compact deterministic summary returned from ``core.finalize_idp_stage``."""

    status: str
    requires_four_eyes: bool
    generated_artifact_ids: list[str] = Field(default_factory=list)
    extracted_data: dict[str, Any] | None = None
    document_context: dict[str, IdpDocumentContext] = Field(default_factory=dict)
