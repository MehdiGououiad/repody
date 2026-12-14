"""Read-only Fraud analysis projection queries over ``pipeline_stage_results``."""

from datetime import datetime
from typing import Any

from sqlalchemy import Text, case, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.contracts import ArtifactRef, FraudFinding, FraudSeverity
from repody_core.infra.models import PipelineStageResult
from repody_core.schemas.fraud import (
    SEVERITY_KEYS,
    FraudAnalysisDetail,
    FraudAnalysisListResponse,
    FraudAnalysisMode,
    FraudAnalysisSummary,
)

FRAUD_STAGE_KINDS = ("fraud_scan", "fraud_pre_check", "fraud_post_verify")
_STAGE_KIND_TO_MODE: dict[str, FraudAnalysisMode] = {
    "fraud_scan": "standalone",
    "fraud_pre_check": "pre_check",
    "fraud_post_verify": "post_verify",
}


def _parse_inspected_at(out: dict[str, Any], fallback: datetime) -> datetime:
    raw = out.get("inspected_at")
    if isinstance(raw, str):
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            return fallback
    return fallback


def _reuse_fields(out: dict[str, Any], fallback: datetime) -> dict[str, Any]:
    raw_idx = out.get("reused_from_stage_index")
    raw_kind = out.get("reused_from_stage_kind")
    return {
        "inspected_at": _parse_inspected_at(out, fallback),
        "reused_inspection": bool(out.get("reused_inspection", False)),
        "reused_from_stage_index": raw_idx
        if isinstance(raw_idx, int) and not isinstance(raw_idx, bool)
        else None,
        "reused_from_stage_kind": raw_kind if isinstance(raw_kind, str) else None,
    }


def _stage_row_to_fraud_summary(row: PipelineStageResult) -> FraudAnalysisSummary:
    out = row.output or {}
    findings = out.get("findings") or []
    artifacts = out.get("generated_artifacts") or []
    return FraudAnalysisSummary(
        id=row.analysis_id or row.id,
        case_id=row.case_id,
        pipeline_id=row.pipeline_run_id,
        mode=_STAGE_KIND_TO_MODE.get(row.stage_kind, "standalone"),
        created_at=row.created_at,
        source_filenames=list(out.get("source_filenames") or []),
        risk_score=int(row.risk_score or 0),
        severity=row.severity or "clean",
        findings_count=len(findings) if isinstance(findings, list) else 0,
        requires_four_eyes=bool(row.requires_four_eyes),
        artifact_count=len(artifacts) if isinstance(artifacts, list) else 0,
        document_type=str(out.get("document_type") or "generic"),
        policy_version=out.get("policy_version"),
        decision_band=out.get("decision_band"),
        score_breakdown=out.get("score_breakdown"),
        **_reuse_fields(out, row.created_at),
    )


def _stage_row_to_fraud_detail(row: PipelineStageResult) -> FraudAnalysisDetail:
    out = row.output or {}
    return FraudAnalysisDetail(
        id=row.analysis_id or row.id,
        case_id=row.case_id,
        pipeline_id=row.pipeline_run_id,
        account_id=row.account_id,
        mode=_STAGE_KIND_TO_MODE.get(row.stage_kind, "standalone"),
        risk_score=int(row.risk_score or 0),
        severity=row.severity or "clean",
        requires_four_eyes=bool(row.requires_four_eyes),
        findings=[FraudFinding.model_validate(item) for item in out.get("findings") or []],
        generated_artifacts=[
            ArtifactRef.model_validate(item) for item in out.get("generated_artifacts") or []
        ],
        source_filenames=list(out.get("source_filenames") or []),
        explanation=out.get("explanation"),
        document_type=str(out.get("document_type") or "generic"),
        policy_version=out.get("policy_version"),
        decision_band=out.get("decision_band"),
        score_breakdown=out.get("score_breakdown"),
        **_reuse_fields(out, row.created_at),
        created_at=row.created_at,
    )


class FraudAnalysesRepo:
    """Focused read projections for Fraud Shield analyses backed by stage receipts."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_fraud_analyses(
        self,
        *,
        account: str | None,
        severity: FraudSeverity | None = None,
        q: str | None = None,
        requires_four_eyes: bool | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> FraudAnalysisListResponse:
        facet_filters: list[Any] = [PipelineStageResult.stage_kind.in_(FRAUD_STAGE_KINDS)]
        if account is not None:
            facet_filters.append(PipelineStageResult.account_id == account)
        if q:
            facet_filters.append(
                or_(
                    PipelineStageResult.analysis_id.icontains(q, autoescape=True),
                    PipelineStageResult.case_id.icontains(q, autoescape=True),
                    PipelineStageResult.pipeline_run_id.icontains(q, autoescape=True),
                    cast(PipelineStageResult.output["source_filenames"], Text).icontains(
                        q, autoescape=True
                    ),
                )
            )

        facet_rows = (
            await self._session.execute(
                select(
                    PipelineStageResult.severity,
                    func.count(PipelineStageResult.id),
                    func.coalesce(
                        func.sum(
                            case((PipelineStageResult.requires_four_eyes.is_(True), 1), else_=0)
                        ),
                        0,
                    ),
                )
                .where(*facet_filters)
                .group_by(PipelineStageResult.severity)
            )
        ).all()
        counts_by_severity: dict[FraudSeverity, int] = dict.fromkeys(SEVERITY_KEYS, 0)
        requires_four_eyes_count = 0
        for sev, cnt, fe_cnt in facet_rows:
            if sev in counts_by_severity:
                counts_by_severity[sev] = int(cnt)
            requires_four_eyes_count += int(fe_cnt or 0)

        list_filters = [*facet_filters]
        if severity is not None:
            list_filters.append(PipelineStageResult.severity == severity)
        if requires_four_eyes is not None:
            list_filters.append(PipelineStageResult.requires_four_eyes.is_(requires_four_eyes))

        total = int(
            (
                await self._session.scalar(
                    select(func.count(PipelineStageResult.id)).where(*list_filters)
                )
            )
            or 0
        )
        if total == 0:
            return FraudAnalysisListResponse(
                items=[],
                total=0,
                counts_by_severity=counts_by_severity,
                requires_four_eyes_count=requires_four_eyes_count,
            )

        rows = list(
            await self._session.scalars(
                select(PipelineStageResult)
                .where(*list_filters)
                .order_by(PipelineStageResult.created_at.desc(), PipelineStageResult.id.desc())
                .offset(offset)
                .limit(limit)
            )
        )
        return FraudAnalysisListResponse(
            items=[_stage_row_to_fraud_summary(row) for row in rows],
            total=total,
            counts_by_severity=counts_by_severity,
            requires_four_eyes_count=requires_four_eyes_count,
        )

    async def get_fraud_analysis(
        self,
        analysis_id: str,
        *,
        account: str | None,
    ) -> FraudAnalysisDetail | None:
        stmt = (
            select(PipelineStageResult)
            .where(
                PipelineStageResult.stage_kind.in_(FRAUD_STAGE_KINDS),
                or_(
                    PipelineStageResult.analysis_id == analysis_id,
                    PipelineStageResult.pipeline_run_id == analysis_id,
                    PipelineStageResult.id == analysis_id,
                ),
            )
            .order_by(PipelineStageResult.stage_index.desc())
            .limit(1)
        )
        if account is not None:
            stmt = stmt.where(PipelineStageResult.account_id == account)
        row = await self._session.scalar(stmt)
        return _stage_row_to_fraud_detail(row) if row else None
