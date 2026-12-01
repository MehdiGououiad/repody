"""PostgreSQL + pgvector repository implementing ``FraudStore``."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Text, case, cast, func, or_, select, text
from sqlalchemy.dialects.postgresql import BIT
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from repody_common.contracts import ArtifactRef, FraudFinding, FraudSeverity
from repody_common.ids import new_id
from repody_fraud.infra.job_repository import SqlFraudJobStore
from repody_fraud.infra.models import (
    DocumentFingerprint,
    FraudAnalysis,
    FraudFindingRow,
    FraudPolicyRow,
)
from repody_fraud.schemas.analyses import (
    SEVERITY_KEYS,
    AnalysisMode,
    AnalysisResponse,
    FingerprintMatch,
    FraudAnalysisListResponse,
    FraudAnalysisSummary,
    PageFingerprint,
)
from repody_fraud.schemas.policy import (
    FraudPolicy,
    ScoreBreakdown,
    get_default_policy,
    resolve_document_type,
)


def _like_pattern(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _pdq_distance(a: str | None, b: str | None) -> int | None:
    if not a or not b or len(a) != len(b):
        return None
    return sum(ch_a != ch_b for ch_a, ch_b in zip(a, b, strict=True))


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
        explanation=row.explanation,
        document_type=resolve_document_type(row.document_type),
        policy_version=row.policy_version,
        decision_band=row.decision_band,  # type: ignore[arg-type]
        score_breakdown=_parse_breakdown(row.score_breakdown),
        created_at=row.created_at,
    )


class SqlFraudStore:
    """Async SQLAlchemy 2.1 + pgvector persistence backend for Fraud Shield."""

    def __init__(self, session: AsyncSession, *, scan_job_id: str | None = None) -> None:
        self._session = session
        self._scan_job_id = scan_job_id

    async def ping(self) -> bool:
        await self._session.execute(text("SELECT 1"))
        return True

    async def get_policy(
        self,
        *,
        account_id: str | None,
        document_type: str,
    ) -> FraudPolicy:
        resolved = resolve_document_type(document_type)
        default_policy = get_default_policy(resolved)

        stmt = (
            select(FraudPolicyRow)
            .where(
                FraudPolicyRow.document_type == resolved,
                or_(
                    FraudPolicyRow.account_id == account_id,
                    FraudPolicyRow.account_id.is_(None),
                )
                if account_id is not None
                else FraudPolicyRow.account_id.is_(None),
            )
            .order_by(
                case((FraudPolicyRow.account_id == account_id, 0), else_=1)
                if account_id is not None
                else FraudPolicyRow.updated_at.desc(),
                FraudPolicyRow.updated_at.desc(),
            )
            .limit(1)
        )
        row = await self._session.scalar(stmt)
        if row is None or not isinstance(row.config_json, dict):
            return default_policy
        merged = {**default_policy.model_dump(), **row.config_json, "document_type": resolved}
        return FraudPolicy.model_validate(merged)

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
        score_breakdown: ScoreBreakdown | None = None,
        fingerprint_batches: list[tuple[str, list[PageFingerprint]]] | None = None,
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
            explanation=explanation,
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
        if fingerprint_batches or self._scan_job_id is not None:
            await self._session.flush()
            for sha256, fingerprints in fingerprint_batches or []:
                self._add_fingerprints(
                    analysis_id=analysis_id,
                    case_id=case_id,
                    account_id=account_id,
                    sha256=sha256,
                    fingerprints=fingerprints,
                )
        if self._scan_job_id is not None:
            await SqlFraudJobStore(self._session).publish(self._scan_job_id, analysis_id)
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
                document_type=resolve_document_type(row.document_type),
                policy_version=row.policy_version,
                decision_band=row.decision_band,  # type: ignore[arg-type]
                score_breakdown=_parse_breakdown(row.score_breakdown),
            )
            for row in rows
        ]
        return FraudAnalysisListResponse(
            items=items,
            total=total,
            counts_by_severity=counts_by_severity,
            requires_four_eyes_count=requires_four_eyes_count,
        )

    def _add_fingerprints(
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
                    phash_bits=cast(fp.phash_bits, BIT(64)),
                    dhash_bits=cast(fp.dhash_bits, BIT(64)),
                    pdq_bits=fp.pdq_bits,
                    object_graph_hash=fp.object_graph_hash,
                    created_at=now,
                )
            )

    async def find_similar_fingerprints(
        self,
        *,
        phash_bits: str,
        account: str | None,
        max_distance: int,
        exclude_case_id: str | None,
        pdq_bits: str | None = None,
        object_graph_hash: str | None = None,
    ) -> list[FingerprintMatch]:
        distance_expr: Any = func.hamming_distance(
            DocumentFingerprint.phash_bits, cast(phash_bits, BIT(64))
        )
        stmt = (
            select(
                DocumentFingerprint.id,
                DocumentFingerprint.analysis_id,
                DocumentFingerprint.case_id,
                DocumentFingerprint.page,
                DocumentFingerprint.sha256,
                DocumentFingerprint.pdq_bits,
                DocumentFingerprint.object_graph_hash,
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
                prior_sha256=row.sha256,
                pdq_hamming_distance=_pdq_distance(row.pdq_bits, pdq_bits),
                object_graph_match=bool(
                    object_graph_hash and row.object_graph_hash == object_graph_hash
                ),
            )
            for row in rows
        ]
