"""Domain schemas for Fraud Shield analyses, evidence artifacts, and fingerprints."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from repody_common.contracts import ArtifactKind, ArtifactRef, FraudFinding, FraudSeverity
from repody_fraud.schemas.policy import DecisionBand, DocumentType, ScoreBreakdown

AnalysisMode = Literal["standalone", "pre_check", "post_verify"]
SEVERITY_KEYS: tuple[FraudSeverity, ...] = ("clean", "low", "medium", "high", "critical")


def evidence_storage_prefix(analysis_id: str) -> str:
    return f"fraud/{analysis_id}/"


class GeneratedEvidence(BaseModel):
    """In-memory visual evidence image emitted by a pure forensic detector."""

    kind: ArtifactKind
    mime_type: str
    data: bytes
    file_name: str


class DetectorResult(BaseModel):
    """Combined findings and visual evidence produced by a detector pass."""

    findings: list[FraudFinding] = Field(default_factory=list)
    evidence: list[tuple[int, GeneratedEvidence]] = Field(default_factory=list)


class AnalysisResponse(BaseModel):
    """Persisted Fraud Shield analysis returned by REST routes."""

    id: str
    case_id: str | None
    account_id: str | None
    mode: AnalysisMode
    risk_score: int = Field(ge=0, le=100)
    severity: FraudSeverity
    short_circuit_recommended: bool
    requires_four_eyes: bool
    findings: list[FraudFinding] = Field(default_factory=list)
    generated_artifacts: list[ArtifactRef] = Field(default_factory=list)
    source_filenames: list[str] = Field(default_factory=list)
    explanation: str | None = None
    document_type: DocumentType = "generic"
    policy_version: str | None = None
    decision_band: DecisionBand | None = None
    score_breakdown: ScoreBreakdown | None = None
    created_at: datetime


class FraudAnalysisSummary(BaseModel):
    """Lightweight analysis summary for the Fraud Shield operations queue."""

    id: str
    case_id: str | None = None
    mode: AnalysisMode
    created_at: datetime
    source_filenames: list[str] = Field(default_factory=list)
    risk_score: int = Field(ge=0, le=100)
    severity: FraudSeverity
    findings_count: int = Field(ge=0)
    short_circuit_recommended: bool
    requires_four_eyes: bool
    artifact_count: int = Field(ge=0)
    document_type: DocumentType = "generic"
    policy_version: str | None = None
    decision_band: DecisionBand | None = None
    score_breakdown: ScoreBreakdown | None = None


class FraudAnalysisListResponse(BaseModel):
    """Paginated Fraud Shield analysis list with severity facets."""

    items: list[FraudAnalysisSummary]
    total: int = Field(ge=0)
    counts_by_severity: dict[FraudSeverity, int]
    requires_four_eyes_count: int = Field(ge=0)


class FingerprintMatch(BaseModel):
    """Recycled-template perceptual-hash match against an earlier case."""

    fingerprint_id: str
    prior_analysis_id: str
    prior_case_id: str | None
    page: int = Field(ge=1)
    hamming_distance: int = Field(ge=0)
    prior_sha256: str | None = None
    pdq_hamming_distance: int | None = None
    object_graph_match: bool = False


class PageFingerprint(BaseModel):
    """Perceptual hashes formatted as bitstrings (64-bit pHash/dHash + optional 256-bit PDQ)."""

    page: int = Field(ge=1)
    phash_bits: str
    dhash_bits: str
    pdq_bits: str | None = None
    object_graph_hash: str | None = None
