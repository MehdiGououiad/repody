"""Typed multi-module pipeline schemas and Hatchet orchestration inputs."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self

from pydantic import ConfigDict, Field, model_validator

from repody_common.contracts import (
    MAX_CASE_FILES,
    ArtifactRef,
    CaseRef,
    FraudInspectFileOutput,
    FraudSeverity,
    IdpDocumentContext,
    IdpExtractDocumentOutput,
)
from repody_common.document_templates import DocumentDef, field_key
from repody_common.models import ApiModel
from repody_core.domain.case_contents import CaseContents
from repody_core.schemas.approvals import ApprovalStatus
from repody_core.schemas.cases import ArtifactCreate, CaseMetadata, PipelineStatus, RunErrorCode
from repody_core.schemas.workflows import WorkflowDefinition
from repody_rules import Rule

PipelineKind = Literal["pipeline", "fraud_scan"]


class IdpDocumentAssignment(ApiModel):
    """Explicitly assign a source on this case to an extraction template."""

    artifact_id: str = Field(min_length=1, max_length=128)
    template: DocumentDef

    @model_validator(mode="after")
    def extraction_requested(self) -> Self:
        if not self.template.wants_extraction:
            raise ValueError("The template must request fields or Markdown.")
        return self


class IdpExtractionStage(ApiModel):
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


def document_names(stage: IdpExtractionStage) -> list[str]:
    """The key of each document's values in the extracted data. The position keeps two documents
    of one template apart."""
    return [
        f"{field_key(entry.template.document_type or entry.template.id) or 'document'}_{position}"
        for position, entry in enumerate(stage.documents, 1)
    ]


class IdpDocumentsStage(IdpExtractionStage):
    kind: Literal["idp_documents"] = "idp_documents"


class PublishedWorkflowStage(IdpExtractionStage):
    """Server-resolved snapshot of a published document workflow."""

    kind: Literal["published_idp_workflow"] = "published_idp_workflow"
    workflow_id: str
    workflow_version: int = Field(ge=1)
    always_approve: bool = False


class WorkflowSourceAssignment(ApiModel):
    artifact_id: str = Field(min_length=1, max_length=128)
    template_id: str = Field(min_length=1, max_length=64)


class IdpWorkflowStageRequest(ApiModel):
    """Start the selected version of a saved workflow with explicit source assignments."""

    kind: Literal["idp_workflow"] = "idp_workflow"
    workflow_id: str = Field(min_length=1, max_length=64)
    workflow_version: int | None = Field(default=None, ge=1)
    documents: list[WorkflowSourceAssignment] = Field(min_length=1, max_length=20)


class FraudPreCheckStage(ApiModel):
    """Run deterministic pre-extraction Fraud Shield checks."""

    kind: Literal["fraud_pre_check"] = "fraud_pre_check"
    document_type: str = Field(default="generic", max_length=80)


class FraudPostVerifyStage(ApiModel):
    """Reuse or run Fraud Shield file inspection after extraction; does not verify extracted fields against the file."""

    kind: Literal["fraud_post_verify"] = "fraud_post_verify"
    document_type: str = Field(default="generic", max_length=80)


class FraudScanStage(ApiModel):
    """Run a single-pass full Tier 1-3 Fraud Shield scan."""

    kind: Literal["fraud_scan"] = "fraud_scan"
    document_type: str = Field(default="generic", max_length=80)
    locale: str | None = Field(default=None, max_length=35)


class FourEyesGateStage(ApiModel):
    """Pause the durable pipeline until Checker approval resolves."""

    kind: Literal["four_eyes_gate"] = "four_eyes_gate"
    approval_id: str | None = Field(
        default=None,
        min_length=1,
        description="Existing review of the original case. Only valid at the first stage. Omit to open a review for this run.",
    )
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


RequestedPipelineStage = Annotated[
    IdpDocumentsStage
    | IdpWorkflowStageRequest
    | FraudPreCheckStage
    | FraudPostVerifyStage
    | FraudScanStage
    | FourEyesGateStage,
    Field(discriminator="kind"),
]


class StartPipelineRequest(ApiModel):
    """Start a durable multi-module pipeline for an existing case."""

    # A pipeline chains a few agents; more stages than this is a malformed request.
    stages: list[RequestedPipelineStage] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def review_current_evidence(self) -> Self:
        if any(
            isinstance(stage, FourEyesGateStage) and stage.approval_id is not None
            for stage in self.stages[1:]
        ):
            raise ValueError(
                "Only the first stage can reference an existing approval. Omit approval_id for subsequent reviews."
            )
        return self


class UploadedWorkflowStage(ApiModel):
    """One published template per file, in upload order."""

    kind: Literal["idp_workflow"] = "idp_workflow"
    workflow_id: str = Field(min_length=1, max_length=64)
    workflow_version: int = Field(ge=1)
    template_ids: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(
        min_length=1, max_length=MAX_CASE_FILES
    )


class DraftWorkflowStage(WorkflowDefinition):
    """Preview an unpublished definition with one sample per template, in order."""

    kind: Literal["idp_draft"] = "idp_draft"
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def require_extraction(self) -> Self:
        if not self.documents or not all(doc.wants_extraction for doc in self.documents):
            raise ValueError("Each draft template must request fields or Markdown.")
        return self


class LaunchPipelineRequest(CaseMetadata):
    """Start a pipeline with fresh sources and reviews owned by the new case."""

    model_config = ConfigDict(extra="forbid")
    stages: list[
        Annotated[
            UploadedWorkflowStage
            | DraftWorkflowStage
            | FraudPreCheckStage
            | FraudPostVerifyStage
            | FourEyesGateStage,
            Field(discriminator="kind"),
        ]
    ] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def require_new_reviews(self) -> Self:
        if any(isinstance(s, FourEyesGateStage) and s.approval_id for s in self.stages):
            raise ValueError("A new case cannot use an existing approval.")
        return self


class StageResultResponse(ApiModel):
    """Persisted output of one completed pipeline stage."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    stage_index: int
    stage_kind: str
    status: str
    analysis_id: str | None = None
    risk_score: int | None = None
    severity: FraudSeverity | None = None
    requires_four_eyes: bool = False
    output: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class PipelineRunResponse(ApiModel):
    """Persisted pipeline execution state."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    case_id: str
    kind: PipelineKind = "pipeline"
    stages: list[PipelineStage]
    status: PipelineStatus
    current_stage_index: int | None = None
    current_stage_kind: str | None = None
    stage_started_at: datetime | None = None
    hatchet_run_id: str | None
    error: str | None = None
    error_code: RunErrorCode | None = None
    latest_approval_id: str | None = None
    stage_results: list[StageResultResponse] = Field(default_factory=list)
    created_at: datetime
    finished_at: datetime | None


class PipelineTaskInput(ApiModel):
    """Input payload for the durable ``pipeline-execute`` Hatchet workflow."""

    pipeline_run_id: str
    case: CaseRef
    stages: list[PipelineStage] = Field(default_factory=list)
    # Absent on older durable histories, which have no pre-credit clock read.
    approval_sla_hours: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    idp_page_limit: int | None = Field(default=None, ge=1, le=200)
    # The pages each document may use, by artifact ID: exactly what its stage holds in credits.
    # Empty on runs started before it existed; they keep ``idp_page_limit`` for every document.
    idp_document_page_limits: dict[str, int] = Field(default_factory=dict)


class ExtractionCreditStart(ApiModel):
    pipeline_id: str
    account_id: str | None
    stage_index: int = Field(ge=0)


def review_checkpoint(approval_id: str) -> tuple[str, int] | None:
    """The run that opened a review and the position of its stage; None when a person opened it.

    Run-owned reviews use the same durable key across worker versions."""
    pipeline_id, _, position = approval_id.rpartition(":review:")
    return (pipeline_id, int(position)) if pipeline_id and position.isdecimal() else None


class PipelineApprovalRequest(ApiModel):
    """Resolve the recorded approval for a single pipeline checkpoint."""

    approval_id: str
    case_id: str
    account_id: str | None
    stage_name: str | None = None
    initial_payload: dict[str, Any] | None = None

    @property
    def checkpoint_pipeline_id(self) -> str | None:
        checkpoint = review_checkpoint(self.approval_id)
        return checkpoint[0] if checkpoint else None


class PipelineApprovalState(ApiModel):
    """Checkpointed result from Core's authoritative approval store."""

    status: ApprovalStatus | Literal["invalid", "timed_out"]
    # Older recorded child results still need the separate status step on replay.
    linked: bool = False
    payload_snapshot: dict[str, Any] | None = None
    checker_decided_at: datetime | None = None


class PipelineStatusUpdate(ApiModel):
    pipeline_id: str
    account_id: str | None
    status: PipelineStatus
    hatchet_run_id: str | None = None
    error: str | None = None
    error_code: RunErrorCode | None = None
    latest_approval_id: str | None = None


class PipelineStatusReceipt(ApiModel):
    # Existing durable runs may replay a successful status write with an empty output.
    accepted: bool = True


class PipelineStageRecord(ApiModel):
    """Checkpointed stage output persisted by Core during pipeline execution."""

    pipeline_id: str
    case_id: str
    account_id: str | None
    stage_index: int
    stage_kind: str
    status: str = "completed"
    analysis_id: str | None = None
    risk_score: int | None = None
    severity: FraudSeverity | None = None
    requires_four_eyes: bool = False
    output: dict[str, Any] = Field(default_factory=dict)
    generated_artifacts: list[ArtifactRef] = Field(default_factory=list)
    # Only the evidence-aware child accepts records with deferred files.
    fraud_files: list[FraudInspectFileOutput] = Field(
        default_factory=list, max_length=MAX_CASE_FILES
    )
    # The pages an IDP stage charges; other stages are not metered.
    metered_pages: int = Field(default=0, ge=0, le=2**31 - 1)
    # What an IDP stage read, for the case list and its search.
    case_contents: CaseContents | None = None


class SplitCase(ApiModel):
    """The case of one invoice of a file that held several."""

    case_id: str
    external_ref: str
    first_page: int = Field(ge=1)
    last_page: int = Field(ge=1)


class SplitChildPlan(ApiModel):
    """Pre-uploaded child case and pipeline to commit atomically with its parent split."""

    case_id: str
    external_ref: str
    first_page: int = Field(ge=1)
    last_page: int = Field(ge=1)
    input_payload: dict[str, Any] = Field(default_factory=dict)
    artifact_id: str
    artifact: ArtifactCreate
    pipeline_id: str
    stages: list[dict[str, Any]]
    dispatch_input: PipelineTaskInput
    idempotency_key: str
    request_sha256: str
    credit_holds: dict[int, int] = Field(default_factory=dict)
    has_fraud_stage: bool = False


class FinalizeIdpStageInput(ApiModel):
    """Non-durable child task input to read IDP reports, run rules, and persist the stage."""

    pipeline_id: str
    case_id: str
    account_id: str | None
    stage_index: int = Field(ge=0)
    stage: IdpDocumentsStage | PublishedWorkflowStage
    extraction_results: list[IdpExtractDocumentOutput]
    carry_fields: bool = False


class FinalizeIdpStageOutput(ApiModel):
    """Compact deterministic summary returned from ``core.finalize_idp_stage``."""

    status: str
    requires_four_eyes: bool
    generated_artifact_ids: list[str] = Field(default_factory=list)
    extracted_data: dict[str, Any] | None = None
    document_context: dict[str, IdpDocumentContext] = Field(default_factory=dict)
