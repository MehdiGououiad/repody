"""Core-owned Fraud Shield scan submission and analysis read schemas (ADR 002)."""

from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from repody_common.contracts import ArtifactRef, FraudFinding, FraudSeverity
from repody_common.models import ApiModel
from repody_core.schemas.cases import PipelineStatus

SEVERITY_KEYS: tuple[FraudSeverity, ...] = ("clean", "low", "medium", "high", "critical")
FraudAnalysisMode = Literal["standalone", "pre_check", "post_verify"]


class FraudScanJobResponse(ApiModel):
    """Status of a Fraud Shield scan orchestrated as a one-stage Core pipeline."""

    id: str
    case_id: str
    pipeline_id: str
    status: PipelineStatus
    analysis_id: str | None = None
    error: str | None = None
    created_at: datetime


class FraudAnalysisSummary(ApiModel):
    """Lightweight Fraud Shield report row for paginated history views."""

    id: str
    case_id: str
    pipeline_id: str
    mode: FraudAnalysisMode
    created_at: datetime
    source_filenames: list[str] = Field(default_factory=list)
    risk_score: int = Field(ge=0, le=100)
    severity: FraudSeverity
    findings_count: int = Field(default=0, ge=0)
    requires_four_eyes: bool = False
    artifact_count: int = Field(default=0, ge=0)
    document_type: str = "generic"
    policy_version: str | None = None
    decision_band: str | None = None
    score_breakdown: dict[str, Any] | None = None
    inspected_at: datetime | None = None
    reused_inspection: bool = False
    reused_from_stage_index: int | None = None
    reused_from_stage_kind: str | None = None


class FraudAnalysisListResponse(ApiModel):
    """Paginated Fraud Shield history with global severity and review facets."""

    items: list[FraudAnalysisSummary]
    total: int
    counts_by_severity: dict[FraudSeverity, int]
    requires_four_eyes_count: int = 0


class FraudAnalysisDetail(ApiModel):
    """Full explainable Fraud Shield report served by Core."""

    id: str
    case_id: str
    pipeline_id: str
    account_id: str | None = None
    mode: FraudAnalysisMode
    risk_score: int = Field(ge=0, le=100)
    severity: FraudSeverity
    requires_four_eyes: bool = False
    findings: list[FraudFinding] = Field(default_factory=list)
    generated_artifacts: list[ArtifactRef] = Field(default_factory=list)
    source_filenames: list[str] = Field(default_factory=list)
    explanation: str | None = None
    document_type: str = "generic"
    policy_version: str | None = None
    decision_band: str | None = None
    score_breakdown: dict[str, Any] | None = None
    inspected_at: datetime | None = None
    reused_inspection: bool = False
    reused_from_stage_index: int | None = None
    reused_from_stage_kind: str | None = None
    created_at: datetime
