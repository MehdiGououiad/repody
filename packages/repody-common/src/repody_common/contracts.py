"""Versioned cross-service and Hatchet orchestration contracts."""

from datetime import datetime
from typing import Any, Literal, Self

from pydantic import Field, JsonValue, model_validator

from repody_common.document_templates import DocumentDef, DocumentKind
from repody_common.models import ApiModel, CamelModel
from repody_common.storage_keys import fraud_prefix

CONTRACT_VERSION = "1.0"

PIPELINE_WORKFLOW = "pipeline-execute"
IDP_EXTRACT_DOCUMENT_TASK = "idp.extract_document.v1"
# The error type an IDP task fails with when it refused a document before sending any page to the
# model (unreadable, locked, too large): Core settles that stage at 0 credits.
IDP_DOCUMENT_REFUSED_ERROR = "DocumentRefusedError"
IDP_REPORT_WRITE_ERROR = "ReportWriteError"
MAX_CASE_FILES = 20
MAX_TASK_PAYLOAD_BYTES = 256 * 1024
MAX_FRAUD_EVIDENCE_BYTES = 2 * 1024 * 1024
MAX_IDP_REPORT_BYTES = 2 * 1024 * 1024
FRAUD_INSPECT_FILE_TASK = "fraud.inspect_file.v1"

ModuleSource = Literal["core", "idp", "fraud"]
ArtifactKind = Literal[
    "source_document",
    "page_preview",
    "json_report",
]
FraudSeverity = Literal["clean", "low", "medium", "high", "critical"]
SignalClass = Literal["hard", "corroborating", "contextual"]
FourEyesDecision = Literal["approved", "rejected", "returned_to_maker"]


class ArtifactRef(ApiModel):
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


class CaseRef(ApiModel):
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


class FraudFinding(ApiModel):
    """Explainable evidence finding produced by Fraud Shield."""

    detector: str
    code: str
    severity: FraudSeverity
    title: str
    detail: str
    page: int | None = Field(default=None, ge=1)
    bbox: tuple[float, float, float, float] | None = None
    source_artifact_id: str | None = None
    signal_class: SignalClass = "corroborating"
    signal_family: str = "general"
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    field_path: str | None = None
    evidence_data: dict[str, Any] | None = None


class FraudInspectFileInput(ApiModel):
    """Input to ``fraud.inspect_file.v1``: stateless forensic inspection of one source file."""

    contract_version: str = CONTRACT_VERSION
    account_id: str | None = None
    source: ArtifactRef
    accept_evidence_ref: bool = False
    document_type: str = "generic"

    @model_validator(mode="after")
    def validate_task_input(self) -> Self:
        if self.source.kind != "source_document":
            raise ValueError("Fraud inspection requires a source document.")
        if len(self.model_dump_json().encode()) > MAX_TASK_PAYLOAD_BYTES:
            raise ValueError("The fraud task exceeds the 256 KiB payload limit.")
        return self


class FraudEvidence(ApiModel):
    findings: list[FraudFinding] = Field(default_factory=list)
    previews: list[ArtifactRef] = Field(default_factory=list)


class FraudEvidenceRef(ApiModel):
    bucket: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    def storage_key(self, source_artifact_id: str) -> str:
        return f"{fraud_prefix(source_artifact_id)}evidence/{self.sha256}.json"


class FraudInspectFileOutput(FraudEvidence):
    """Single-file forensic report returned by ``fraud.inspect_file.v1``."""

    contract_version: str = CONTRACT_VERSION
    source_artifact_id: str
    file_sha256: str
    policy_version: str
    document_type: str = "generic"
    page_count: int = Field(default=0, ge=0)
    incomplete_page_coverage: bool = False
    requires_review: bool = False
    review_codes: list[str] = Field(default_factory=list)
    risk_score: int = Field(default=0, ge=0, le=100)
    severity: FraudSeverity = "clean"
    evidence_ref: FraudEvidenceRef | None = None


CheckStatus = Literal["confirmed", "mismatch", "not_checked"]
CheckSource = Literal["pdf_text", "ocr"]
CheckReason = Literal["sign", "check_digits", "day_month", "missing", "required"]


class ValueCheck(ApiModel):
    """One extracted value looked up in the text printed on the document."""

    status: CheckStatus = Field(
        description="``confirmed``: printed on the document. ``mismatch``: printed nowhere on it. "
        "``not_checked``: the printed text could not be read, or a name or small number was not "
        "found in it. The last two need a review."
    )
    source: CheckSource | None = Field(
        default=None, description="Where the printed text came from: the PDF itself, or OCR."
    )
    reason: CheckReason | None = Field(
        default=None,
        description="Why a value does not count as confirmed. ``sign``: printed with the other "
        "sign, or with both on a credit note. ``check_digits``: it is not a valid IBAN. ``day_month``: its day and month may be "
        "swapped. ``missing``: nothing was read, but the document prints one. ``required``: "
        "nothing was read, and the template requires a value. None for any other case.",
    )
    page: int | None = Field(
        default=None, ge=1, description="The page that prints the value, when only one does."
    )
    box: tuple[float, float, float, float] | None = Field(
        default=None,
        description="Left, top, right and bottom of the printed line, as shares of the page's "
        "width and height. None when the value is printed more than once.",
    )


class ExtractionMeta(CamelModel):
    extraction_ms: int = 0
    fields_extracted: int = 0
    pages_rendered: int = 0
    pages_sent: int = 0
    raw_text: str | None = Field(default=None, description="The model's JSON answer.")
    markdown_text: str | None = None
    other_kind: DocumentKind | None = Field(
        default=None,
        description="What the file is, when it is not the template's ``expectedKind``.",
    )
    invoice_count: int | None = Field(
        default=None,
        ge=2,
        description="How many invoices its pages belong to, when it is more than one. An "
        "estimate: two invoices on the same page count as one.",
    )
    invoice_starts: list[int] = Field(
        default_factory=list,
        description="The first page (from 1) of each of several invoices. Empty when there is "
        "one, or when a page leaves a doubt.",
    )
    error: str | None = Field(
        default=None, description="Why extraction failed or its answer was unusable."
    )


class IdpExtractDocumentInput(ApiModel):
    """The exact template and source of a single, database-independent extraction."""

    account_id: str | None = None
    source: ArtifactRef
    template: DocumentDef
    # Pages read at most: Core sets it when the run's credits were reserved for that many pages.
    page_limit: int | None = Field(default=None, ge=1, le=200)
    locale: str | None = Field(default=None, max_length=35)

    @model_validator(mode="after")
    def validate_task_input(self) -> Self:
        if self.source.kind != "source_document":
            raise ValueError("Extraction requires a source document.")
        if not self.template.wants_extraction:
            raise ValueError("The document template must request fields or Markdown.")
        if len(self.model_dump_json().encode()) > MAX_TASK_PAYLOAD_BYTES:
            raise ValueError("The document task exceeds the 256 KiB payload limit.")
        return self


class IdpDocumentExtraction(ApiModel):
    """The persisted JSON report referenced by the extraction task's result."""

    fields: dict[str, JsonValue]
    # By value: ``total``, ``line_items[0].unit_price``. A value without an entry has no check (a
    # choice, a small whole number printed somewhere on the page). Empty in reports made before.
    checks: dict[str, ValueCheck] = Field(default_factory=dict)
    meta: ExtractionMeta

    @property
    def unconfirmed(self) -> list[str]:
        """The values a reviewer must look at."""
        return sorted(key for key, check in self.checks.items() if check.status != "confirmed")


class IdpExtractDocumentOutput(ApiModel):
    """Extraction results are stored as an artifact, keeping the Hatchet payload small."""

    report: ArtifactRef
    pages_processed: int = Field(ge=0)
    requires_review: bool

    def validate_source(self, artifact_id: str) -> None:
        if (
            self.report.source_artifact_id != artifact_id
            or self.report.module != "idp"
            or self.report.kind != "json_report"
        ):
            raise ValueError("IDP returned a report for a different source.")


class IdpDocumentContext(ApiModel):
    """Context for one key in the IDP stage's extracted data."""

    document_type: str | None = None
    locale: str | None = None
    unconfirmed_fields: list[str] = Field(default_factory=list)


class FourEyesApprovalEvent(ApiModel):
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
