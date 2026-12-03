"""Fraud Shield analyses and the evidence images they store."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from repody_common.contracts import ArtifactKind, ArtifactRef, FraudFinding, FraudSeverity
from repody_fraud.schemas.policy import DecisionBand, DocumentType, ScoreBreakdown

AnalysisMode = Literal["standalone", "pre_check", "post_verify"]


def evidence_storage_prefix(analysis_id: str) -> str:
    return f"fraud/{analysis_id}/"


class GeneratedEvidence(BaseModel):
    """An image produced while scanning (a page preview), stored next to the analysis."""

    kind: ArtifactKind
    mime_type: str
    data: bytes
    file_name: str


class AnalysisResponse(BaseModel):
    """A stored Fraud Shield analysis."""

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
    document_type: DocumentType = "generic"
    policy_version: str | None = None
    decision_band: DecisionBand | None = None
    score_breakdown: ScoreBreakdown | None = None
    created_at: datetime
