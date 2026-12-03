"""PostgreSQL repository implementing ``FraudStore``."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from repody_common.contracts import ArtifactRef, FraudFinding, FraudSeverity
from repody_common.ids import new_id
from repody_fraud.infra.models import FraudAnalysis, FraudFindingRow
from repody_fraud.schemas.analyses import AnalysisMode, AnalysisResponse
from repody_fraud.schemas.policy import ScoreBreakdown, resolve_document_type


def _parse_breakdown(raw: dict[str, Any] | None) -> ScoreBreakdown | None:
    if not isinstance(raw, dict):
        return None
    return ScoreBreakdown.model_validate(raw)


def _analysis_to_schema(row: FraudAnalysis) -> AnalysisResponse:
    return AnalysisResponse(
        id=row.id,
        case_id=row.case_id,
        account_id=row.account_id,
        mode=row.mode,
        risk_score=row.risk_score,
        severity=row.severity,
        short_circuit_recommended=row.short_circuit_recommended,
        requires_four_eyes=row.requires_four_eyes,
        findings=[
            FraudFinding(
                detector=f.detector,
                tier=f.tier,  # type: ignore[arg-type]
                code=f.code,
                severity=f.severity,
                title=f.title,
                detail=f.detail,
                page=f.page,
                bbox=tuple(f.bbox) if f.bbox else None,  # type: ignore[arg-type]
                source_artifact_id=f.source_artifact_id,
                evidence_artifact_id=f.evidence_artifact_id,
                signal_class=f.signal_class,  # type: ignore[arg-type]
                signal_family=f.signal_family,
                confidence=float(f.confidence),
                field_path=f.field_path,
                evidence_data=f.evidence_data,
            )
            for f in row.findings
        ],
        generated_artifacts=[ArtifactRef.model_validate(item) for item in row.generated_artifacts],
        source_filenames=list(row.source_filenames or []),
        document_type=resolve_document_type(row.document_type),
        policy_version=row.policy_version,
        decision_band=row.decision_band,  # type: ignore[arg-type]
        score_breakdown=_parse_breakdown(row.score_breakdown),
        created_at=row.created_at,
    )


class SqlFraudStore:
    """Async SQLAlchemy persistence for Fraud Shield analyses."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def ping(self) -> bool:
        await self._session.execute(text("SELECT 1"))
        return True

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
    ) -> AnalysisResponse:
        now = datetime.now(UTC)
        resolved_doc_type = (
            resolve_document_type(score_breakdown.document_type) if score_breakdown else "generic"
        )
        row = FraudAnalysis(
            id=analysis_id,
            case_id=case_id,
            account_id=account_id,
            mode=mode,
            risk_score=risk_score,
            severity=severity,
            short_circuit_recommended=short_circuit_recommended,
            requires_four_eyes=requires_four_eyes,
            generated_artifacts=[a.model_dump(mode="json") for a in generated_artifacts],
            source_filenames=list(source_filenames or []),
            document_type=resolved_doc_type,
            policy_version=score_breakdown.policy_version if score_breakdown else None,
            decision_band=score_breakdown.decision_band if score_breakdown else None,
            score_breakdown=score_breakdown.model_dump(mode="json") if score_breakdown else None,
            created_at=now,
            findings=[
                FraudFindingRow(
                    id=new_id("ff"),
                    analysis_id=analysis_id,
                    detector=item.detector,
                    tier=item.tier,
                    code=item.code,
                    severity=item.severity,
                    title=item.title,
                    detail=item.detail,
                    page=item.page,
                    bbox=list(item.bbox) if item.bbox else None,
                    source_artifact_id=item.source_artifact_id,
                    evidence_artifact_id=item.evidence_artifact_id,
                    signal_class=item.signal_class,
                    signal_family=item.signal_family,
                    confidence=float(item.confidence),
                    field_path=item.field_path,
                    evidence_data=item.evidence_data,
                )
                for item in findings
            ],
        )
        self._session.add(row)
        await self._session.commit()
        return _analysis_to_schema(row)

    async def get_analysis(
        self,
        analysis_id: str,
        *,
        account: str | None,
    ) -> AnalysisResponse | None:
        stmt = (
            select(FraudAnalysis)
            .options(selectinload(FraudAnalysis.findings))
            .where(FraudAnalysis.id == analysis_id)
        )
        if account is not None:
            stmt = stmt.where(FraudAnalysis.account_id == account)
        row = await self._session.scalar(stmt)
        return _analysis_to_schema(row) if row else None
