"""PostgreSQL + pgvector repository implementing ``FraudStore``."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Text, case, cast, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from repody_common.contracts import ArtifactRef, FraudFinding, FraudSeverity
from repody_common.ids import new_id
from repody_fraud.infra.models import DocumentFingerprint, FraudAnalysis, FraudFindingRow
from repody_fraud.schemas.analyses import (
    SEVERITY_KEYS,
    AnalysisMode,
    AnalysisResponse,
    FingerprintMatch,
    FraudAnalysisListResponse,
    FraudAnalysisSummary,
    PageFingerprint,
)


def _like_pattern(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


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
                evidence_artifact_id=f.evidence_artifact_id,
            )
            for f in row.findings
        ],
        generated_artifacts=[ArtifactRef.model_validate(item) for item in row.generated_artifacts],
        source_filenames=list(row.source_filenames or []),
        explanation=row.explanation,
        created_at=row.created_at,
    )


class SqlFraudStore:
    """Async SQLAlchemy 2.1 + pgvector persistence backend for Fraud Shield."""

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
        explanation: str | None,
    ) -> AnalysisResponse:
        now = datetime.now(UTC)
        row = FraudAnalysis(
            id=analysis_id,
            case_id=case_id,
            account_id=account_id,
            mode=mode,
            risk_score=risk_score,
            severity=severity,
            short_circuit_recommended=short_circuit_recommended,
            requires_four_eyes=requires_four_eyes,
            explanation=explanation,
            generated_artifacts=[a.model_dump(mode="json") for a in generated_artifacts],
            source_filenames=list(source_filenames or []),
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
                    evidence_artifact_id=item.evidence_artifact_id,
                )
                for item in findings
            ],
        )
        self._session.add(row)
        await self._session.commit()
        await self._session.refresh(row, attribute_names=["findings"])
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

    async def list_analyses(
        self,
        *,
        account: str | None,
        severity: FraudSeverity | None = None,
        q: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> FraudAnalysisListResponse:
        facet_filters: list[Any] = []
        if account is not None:
            facet_filters.append(FraudAnalysis.account_id == account)
        if q:
            pattern = _like_pattern(q)
            facet_filters.append(
                or_(
                    FraudAnalysis.id.ilike(pattern, escape="\\"),
                    FraudAnalysis.case_id.ilike(pattern, escape="\\"),
                    cast(FraudAnalysis.source_filenames, Text).ilike(pattern, escape="\\"),
                )
            )

        facet_stmt = (
            select(
                FraudAnalysis.severity,
                func.count(FraudAnalysis.id),
                func.coalesce(
                    func.sum(case((FraudAnalysis.requires_four_eyes.is_(True), 1), else_=0)),
                    0,
                ),
            )
            .where(*facet_filters)
            .group_by(FraudAnalysis.severity)
        )
        facet_rows = (await self._session.execute(facet_stmt)).all()
        counts_by_severity: dict[FraudSeverity, int] = dict.fromkeys(SEVERITY_KEYS, 0)
        requires_four_eyes_count = 0
        for sev, cnt, four_eyes_cnt in facet_rows:
            if sev in counts_by_severity:
                counts_by_severity[sev] = int(cnt)
            requires_four_eyes_count += int(four_eyes_cnt or 0)

        total = (
            counts_by_severity[severity]
            if severity is not None
            else sum(counts_by_severity.values())
        )
        if total == 0:
            return FraudAnalysisListResponse(
                items=[],
                total=0,
                counts_by_severity=counts_by_severity,
                requires_four_eyes_count=requires_four_eyes_count,
            )

        list_filters = [*facet_filters]
        if severity is not None:
            list_filters.append(FraudAnalysis.severity == severity)

        rows = list(
            await self._session.scalars(
                select(FraudAnalysis)
                .where(*list_filters)
                .order_by(FraudAnalysis.created_at.desc(), FraudAnalysis.id.desc())
                .offset(offset)
                .limit(limit)
            )
        )
        if not rows:
            return FraudAnalysisListResponse(
                items=[],
                total=total,
                counts_by_severity=counts_by_severity,
                requires_four_eyes_count=requires_four_eyes_count,
            )

        analysis_ids = [row.id for row in rows]
        finding_rows = (
            await self._session.execute(
                select(FraudFindingRow.analysis_id, func.count(FraudFindingRow.id))
                .where(FraudFindingRow.analysis_id.in_(analysis_ids))
                .group_by(FraudFindingRow.analysis_id)
            )
        ).all()
        findings_counts = {aid: int(cnt) for aid, cnt in finding_rows}

        items = [
            FraudAnalysisSummary(
                id=row.id,
                case_id=row.case_id,
                mode=row.mode,
                created_at=row.created_at,
                source_filenames=list(row.source_filenames or []),
                risk_score=row.risk_score,
                severity=row.severity,
                findings_count=findings_counts.get(row.id, 0),
                short_circuit_recommended=row.short_circuit_recommended,
                requires_four_eyes=row.requires_four_eyes,
                artifact_count=len(row.generated_artifacts or []),
            )
            for row in rows
        ]
        return FraudAnalysisListResponse(
            items=items,
            total=total,
            counts_by_severity=counts_by_severity,
            requires_four_eyes_count=requires_four_eyes_count,
        )

    async def store_fingerprints(
        self,
        *,
        analysis_id: str,
        case_id: str | None,
        account_id: str | None,
        sha256: str,
        fingerprints: list[PageFingerprint],
    ) -> None:
        now = datetime.now(UTC)
        for fp in fingerprints:
            self._session.add(
                DocumentFingerprint(
                    id=new_id("fp"),
                    analysis_id=analysis_id,
                    case_id=case_id,
                    account_id=account_id,
                    page=fp.page,
                    sha256=sha256,
                    phash_bits=fp.phash_bits,
                    dhash_bits=fp.dhash_bits,
                    created_at=now,
                )
            )
        await self._session.commit()

    async def find_similar_fingerprints(
        self,
        *,
        phash_bits: str,
        account: str | None,
        max_distance: int,
        exclude_case_id: str | None,
    ) -> list[FingerprintMatch]:
        distance_expr: Any = func.hamming_distance(DocumentFingerprint.phash_bits, phash_bits)
        stmt = (
            select(
                DocumentFingerprint.id,
                DocumentFingerprint.analysis_id,
                DocumentFingerprint.case_id,
                DocumentFingerprint.page,
                distance_expr.label("distance"),
            )
            .where(distance_expr <= max_distance)
            .order_by(distance_expr.asc())
            .limit(5)
        )
        if account is not None:
            stmt = stmt.where(DocumentFingerprint.account_id == account)
        if exclude_case_id is not None:
            stmt = stmt.where(DocumentFingerprint.case_id != exclude_case_id)
        rows = (await self._session.execute(stmt)).all()
        return [
            FingerprintMatch(
                fingerprint_id=row.id,
                prior_analysis_id=row.analysis_id,
                prior_case_id=row.case_id,
                page=row.page,
                hamming_distance=int(row.distance),
            )
            for row in rows
        ]
