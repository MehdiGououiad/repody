"""Versioned cross-service and Hatchet orchestration contracts."""

from datetime import datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, Field, JsonValue, model_validator

from repody_common.document_templates import DocumentDef
from repody_common.models import CamelModel

CONTRACT_VERSION = "1.0"

PIPELINE_WORKFLOW = "pipeline-execute"
IDP_STAGE_TASK = "idp.extract_and_validate"
IDP_EXTRACT_DOCUMENT_TASK = "idp.extract_document.v1"
IDP_CAPPED_EXTRACT_TASK = "idp.extract_document.v2"
MAX_TASK_PAYLOAD_BYTES = 256 * 1024
MAX_IDP_REPORT_BYTES = 2 * 1024 * 1024
FRAUD_PRE_CHECK_TASK = "fraud.pre_check"
FRAUD_POST_VERIFY_TASK = "fraud.post_verify"
FRAUD_SCAN_TASK = "fraud.scan_case"

ModuleSource = Literal["core", "idp", "fraud", "operator"]
ArtifactKind = Literal[
    "source_document",
    "page_preview",
    "pdf_revision_diff",
    "forensic_heatmap",
    "browser_screenshot",
    "playwright_trace",
    "json_report",
]
FraudSeverity = Literal["clean", "low", "medium", "high", "critical"]
SignalClass = Literal["hard", "corroborating", "contextual"]
FourEyesDecision = Literal["approved", "rejected", "returned_to_maker"]


class ArtifactRef(BaseModel):
    """Reference to an immutable object stored in S3."""

    artifact_id: str
    module: ModuleSource
    kind: ArtifactKind
    storage_key: str
    sha256: str
    mime_type: str
    byte_size: int = Field(ge=0)
    bucket: str | None = None
    source_artifact_id: str | None = None
    page: int | None = Field(default=None, ge=1)


class CaseRef(BaseModel):
    """Domain-agnostic unit of work orchestrated by ``repody-core``.

    Supports document cases, pure-JSON standalone Computer-Use payloads, and
    combined multi-module pipelines without hardwiring every case to documents.
    """

    contract_version: str = CONTRACT_VERSION
    case_id: str
    account_id: str | None = None
    external_ref: str | None = None
    input_payload: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[ArtifactRef] = Field(default_factory=list)


class FraudFinding(BaseModel):
    """Explainable evidence finding produced by Fraud Shield."""

    detector: str
    tier: Literal[1, 2, 3]
    code: str
    severity: FraudSeverity
    title: str
    detail: str
    page: int | None = Field(default=None, ge=1)
    bbox: tuple[float, float, float, float] | None = None
    source_artifact_id: str | None = None
    evidence_artifact_id: str | None = None
    signal_class: SignalClass = "corroborating"
    signal_family: str = "general"
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    field_path: str | None = None
    evidence_data: dict[str, Any] | None = None


class FraudPreCheckInput(BaseModel):
    """Input to ``fraud.pre_check`` before expensive VLM extraction."""

    contract_version: str = CONTRACT_VERSION
    case: CaseRef
    artifacts: list[ArtifactRef]
    document_type: str = "generic"
    stage_id: str | None = None


class FraudPreCheckOutput(BaseModel):
    """Deterministic Tier-1 PDF, signature, and template-reuse result."""

    contract_version: str = CONTRACT_VERSION
    analysis_id: str
    risk_score: int = Field(ge=0, le=100)
    severity: FraudSeverity
    short_circuit_recommended: bool = False
    # Added in December 2026 (ADR 015): an older Fraud worker leaves it out, read as False.
    requires_four_eyes: bool = False
    incomplete_page_coverage: bool = False
    document_type: str = "generic"
    policy_version: str | None = None
    decision_band: str | None = None
    score_breakdown: dict[str, Any] | None = None
    source_filenames: list[str] = Field(default_factory=list)
    findings: list[FraudFinding] = Field(default_factory=list)
    generated_artifacts: list[ArtifactRef] = Field(default_factory=list)


SecondRead = Literal["agreed", "disagreed", "failed"]


class ExtractionMeta(CamelModel):
    extraction_ms: int = 0
    fields_extracted: int = 0
    pages_rendered: int = 0
    pages_sent: int = 0
    raw_text: str | None = Field(default=None, description="The model's JSON answer.")
    markdown_text: str | None = None
    error: str | None = Field(
        default=None, description="Why extraction failed or its answer was unusable."
    )
    second_read: SecondRead | None = Field(
        default=None,
        description="The check read of the document at another size (AUDIT_SECOND_READ): its "
        "fields all agreed with the first read, some did not (``unconfirmed``), or it could not "
        "be read. None: no second read.",
    )
    unconfirmed: dict[str, Any] = Field(
        default_factory=dict,
        description="The fields the two reads disagree on, with the second read's value (the "
        "report shows the first). They are flagged, and the run needs review.",
    )


class IdpExtractDocumentInput(BaseModel):
    """The exact template and source of a single, database-independent extraction."""

    account_id: str | None = None
    source: ArtifactRef
    template: DocumentDef

    @model_validator(mode="after")
    def validate_task_input(self) -> Self:
        if self.source.kind != "source_document":
            raise ValueError("Extraction requires a source document.")
        if not self.template.wants_extraction:
            raise ValueError("The document template must request fields or Markdown.")
        if len(self.model_dump_json().encode()) > MAX_TASK_PAYLOAD_BYTES:
            raise ValueError("The document task exceeds the 256 KiB payload limit.")
        return self


class IdpCappedExtractDocumentInput(IdpExtractDocumentInput):
    """Extraction with a required page limit for a Core credit reservation."""

    page_limit: int = Field(ge=1, le=200)


class IdpDocumentExtraction(BaseModel):
    """The persisted JSON report referenced by the extraction task's result."""

    fields: dict[str, JsonValue]
    meta: ExtractionMeta


class IdpExtractDocumentOutput(BaseModel):
    """Extraction results are stored as an artifact, keeping the Hatchet payload small."""

    report: ArtifactRef
    pages_processed: int = Field(ge=0)
    requires_review: bool


class IdpStageInput(BaseModel):
    """Input to ``idp.extract_and_validate``."""

    contract_version: str = CONTRACT_VERSION
    case: CaseRef
    workflow_id: str
    artifacts: list[ArtifactRef]
    stage_id: str | None = None


class IdpDocumentContext(BaseModel):
    """Context for one key in the IDP stage's extracted data."""

    document_type: str | None = None
    locale: str | None = None
    second_read: SecondRead | None = None
    unconfirmed_fields: list[str] = Field(default_factory=list)


class IdpStageOutput(BaseModel):
    """Structured extraction and rule-evaluation summary returned to core."""

    contract_version: str = CONTRACT_VERSION
    idp_run_id: str
    outcome: Literal["passed", "warning", "failed"]
    extracted_data: dict[str, Any] = Field(default_factory=dict)
    document_context: dict[str, IdpDocumentContext] = Field(default_factory=dict)
    flagged_fields: list[str] = Field(default_factory=list)
    pages_processed: int = Field(default=0, ge=0)


class FraudPostVerifyInput(BaseModel):
    """Input to ``fraud.post_verify`` (Tier-2 math/logic + Tier-3 visual localization)."""

    contract_version: str = CONTRACT_VERSION
    case: CaseRef
    artifacts: list[ArtifactRef]
    extracted_data: dict[str, Any] = Field(default_factory=dict)
    document_context: dict[str, IdpDocumentContext] = Field(default_factory=dict)
    pre_check_analysis_id: str | None = None
    document_type: str = "generic"
    stage_id: str | None = None


class FraudPostVerifyOutput(BaseModel):
    """Post-extraction verification and visual tampering localization output."""

    contract_version: str = CONTRACT_VERSION
    analysis_id: str
    risk_score: int = Field(ge=0, le=100)
    severity: FraudSeverity
    requires_four_eyes: bool
    incomplete_page_coverage: bool = False
    document_type: str = "generic"
    policy_version: str | None = None
    decision_band: str | None = None
    score_breakdown: dict[str, Any] | None = None
    source_filenames: list[str] = Field(default_factory=list)
    findings: list[FraudFinding] = Field(default_factory=list)
    generated_artifacts: list[ArtifactRef] = Field(default_factory=list)


class FraudScanInput(BaseModel):
    """Input to ``fraud.scan_case`` (single-pass full Tier 1-3 forensic scan)."""

    contract_version: str = CONTRACT_VERSION
    case: CaseRef
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    extracted_data: dict[str, Any] = Field(default_factory=dict)
    document_context: dict[str, IdpDocumentContext] = Field(default_factory=dict)
    document_type: str = "generic"
    locale: str | None = None
    stage_id: str | None = None


class FraudScanOutput(BaseModel):
    """Full single-pass Fraud Shield report returned to Core."""

    contract_version: str = CONTRACT_VERSION
    analysis_id: str
    risk_score: int = Field(ge=0, le=100)
    severity: FraudSeverity
    short_circuit_recommended: bool = False
    requires_four_eyes: bool = False
    incomplete_page_coverage: bool = False
    document_type: str = "generic"
    policy_version: str | None = None
    decision_band: str | None = None
    score_breakdown: dict[str, Any] | None = None
    source_filenames: list[str] = Field(default_factory=list)
    findings: list[FraudFinding] = Field(default_factory=list)
    generated_artifacts: list[ArtifactRef] = Field(default_factory=list)


class FourEyesApprovalEvent(BaseModel):
    """Signed Maker-Checker decision that resumes a paused Hatchet durable task."""

    contract_version: str = CONTRACT_VERSION
    approval_id: str
    case_id: str
    payload_sha256: str = Field(min_length=64, max_length=64)
    maker_sub: str = Field(min_length=1)
    checker_sub: str = Field(min_length=1)
    decision: FourEyesDecision
    note: str = ""
    decided_at: datetime

    @model_validator(mode="after")
    def _enforce_four_eyes(self) -> Self:
        if self.maker_sub == self.checker_sub:
            raise ValueError("Four-eyes violation: checker_sub must differ from maker_sub.")
        return self
