"""Protocol ports for persistence and object storage."""

from typing import Protocol

from repody_common.contracts import ArtifactRef, FraudFinding, FraudSeverity
from repody_fraud.schemas.analyses import AnalysisMode, AnalysisResponse
from repody_fraud.schemas.policy import ScoreBreakdown


class FraudStore(Protocol):
    """Persistence port for Fraud Shield analyses."""

    async def ping(self) -> bool: ...

    async def save_analysis(
        self,
        *,
        analysis_id: str,
        case_id: str | None,
        account_id: str | None,
        mode: AnalysisMode,
        risk_score: int,
        severity: FraudSeverity,
        short_circuit_recommended: bool,
        requires_four_eyes: bool,
        findings: list[FraudFinding],
        generated_artifacts: list[ArtifactRef],
        source_filenames: list[str] | None = None,
        score_breakdown: ScoreBreakdown | None = None,
    ) -> AnalysisResponse: ...

    async def get_analysis(
        self,
        analysis_id: str,
        *,
        account: str | None,
    ) -> AnalysisResponse | None: ...


class ArtifactStorage(Protocol):
    """S3-compatible object storage port: source files in, page previews out."""

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None: ...

    async def get_bytes(
        self, key: str, *, bucket: str | None = None, max_bytes: int | None = None
    ) -> bytes: ...
