"""Protocol ports for persistence, object storage, and swappable forensic engines."""

from typing import Protocol

from repody_common.contracts import ArtifactRef, FraudFinding, FraudSeverity
from repody_common.ports import VisualExplainer as VisualExplainer
from repody_fraud.detectors.ingest import NormalizedDocument
from repody_fraud.schemas.analyses import (
    AnalysisMode,
    AnalysisResponse,
    DetectorResult,
    FingerprintMatch,
    FraudAnalysisListResponse,
    PageFingerprint,
)
from repody_fraud.schemas.policy import DecisionBand, DocumentType, FraudPolicy, ScoreBreakdown


class FraudStore(Protocol):
    """Persistence port for Fraud Shield analyses, policies, and perceptual fingerprints."""

    async def ping(self) -> bool: ...

    async def get_policy(
        self,
        *,
        account_id: str | None,
        document_type: str,
    ) -> FraudPolicy: ...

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
        explanation: str | None,
        document_type: DocumentType = "generic",
        policy_version: str | None = None,
        decision_band: DecisionBand | None = None,
        score_breakdown: ScoreBreakdown | None = None,
    ) -> AnalysisResponse: ...

    async def get_analysis(
        self,
        analysis_id: str,
        *,
        account: str | None,
    ) -> AnalysisResponse | None: ...

    async def list_analyses(
        self,
        *,
        account: str | None,
        severity: FraudSeverity | None = None,
        q: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> FraudAnalysisListResponse: ...

    async def store_fingerprints(
        self,
        *,
        analysis_id: str,
        case_id: str | None,
        account_id: str | None,
        sha256: str,
        fingerprints: list[PageFingerprint],
    ) -> None: ...

    async def find_similar_fingerprints(
        self,
        *,
        phash_bits: str,
        account: str | None,
        max_distance: int,
        exclude_case_id: str | None,
        pdq_bits: str | None = None,
        object_graph_hash: str | None = None,
    ) -> list[FingerprintMatch]: ...


class ArtifactStorage(Protocol):
    """S3-compatible object storage port for reading source files and storing evidence PNGs."""

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None: ...

    async def get_bytes(self, key: str) -> bytes: ...


class VisualTamperingDetector(Protocol):
    """Swappable Tier-3 visual tampering localizer (e.g., tiled CAT-Net v2 / SAFIRE ONNX)."""

    name: str

    def is_available(self) -> bool: ...

    def analyze_document_sync(
        self,
        document: NormalizedDocument,
        *,
        max_pages: int = 5,
    ) -> DetectorResult: ...


class GenAiDetector(Protocol):
    """Swappable Tier-3 synthetic / AI-generated document detector (e.g., commfor-model-384 / RINE)."""

    name: str

    def is_available(self) -> bool: ...

    def analyze_document_sync(
        self,
        document: NormalizedDocument,
        *,
        max_pages: int = 5,
    ) -> DetectorResult: ...
