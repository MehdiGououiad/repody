"""Bind one complete Fraud inspection batch to the case before routing any stage."""

import hashlib
from typing import Any

from repody_common.contracts import (
    CONTRACT_VERSION,
    MAX_FRAUD_EVIDENCE_BYTES,
    ArtifactRef,
    CaseRef,
    FraudEvidence,
    FraudFinding,
    FraudInspectFileInput,
    FraudInspectFileOutput,
    FraudSeverity,
)
from repody_core.app.ports import CaseArtifactStorage, StageInvoker
from repody_core.schemas.pipelines import (
    FraudPostVerifyStage,
    FraudPreCheckStage,
    FraudScanStage,
    PipelineStageRecord,
)

_MAX_STORED_EVIDENCE_PER_STAGE = 8 * 1024 * 1024
_SEVERITY_RANK: dict[FraudSeverity, int] = {
    "clean": 0,
    "low": 1,
    "medium": 2,
    "high": 3,
    "critical": 4,
}


def _validate_source(source: ArtifactRef, result: FraudInspectFileOutput) -> None:
    if result.contract_version != CONTRACT_VERSION:
        raise ValueError("Fraud returned an unsupported contract version.")
    if result.file_sha256.lower() != source.sha256.lower():
        raise ValueError("Fraud returned a different document digest.")
    if result.evidence_ref and (result.findings or result.previews):
        raise ValueError("Fraud returned both inline and stored evidence.")
    _validate_evidence(source.artifact_id, result)


def _validate_evidence(source_id: str, result: FraudEvidence) -> None:
    if any(f.source_artifact_id != source_id for f in result.findings):
        raise ValueError("Fraud returned a finding for a different source.")
    if any(
        ref.source_artifact_id != source_id or ref.module != "fraud" or ref.kind != "page_preview"
        for ref in result.previews
    ):
        raise ValueError("Fraud returned an invalid preview.")


async def inspect_sources(
    artifacts: list[ArtifactRef],
    account_id: str | None,
    document_type: str,
    invoker: StageInvoker,
    *,
    stage_id: str,
) -> list[FraudInspectFileOutput]:
    """Match by artifact ID, even when two source documents have identical bytes."""
    sources = {ref.artifact_id: ref for ref in artifacts}
    if not sources or len(sources) != len(artifacts):
        raise ValueError("Fraud requires distinct source document IDs.")
    batch = await invoker.inspect_files(
        [
            FraudInspectFileInput(
                account_id=account_id,
                source=ref,
                document_type=document_type,
                accept_evidence_ref=True,
            )
            for ref in artifacts
        ],
        stage_id=stage_id,
    )
    results = {item.source_artifact_id: item for item in batch}
    if len(results) != len(batch) or results.keys() != sources.keys():
        raise ValueError("Fraud must return exactly one result for each source document.")
    if not batch[0].policy_version.strip() or any(
        item.policy_version != batch[0].policy_version for item in batch
    ):
        raise ValueError("Fraud results must share a single policy version.")
    for source_id, source in sources.items():
        _validate_source(source, results[source_id])
    return [results[source_id] for source_id in sources]


def _fraud_analysis_id(
    account_id: str | None,
    policy_version: str,
    artifacts: list[ArtifactRef],
    document_type: str = "generic",
) -> str:
    files = sorted(f"{ref.artifact_id}:{ref.sha256.lower()}" for ref in artifacts)
    normalized_type = document_type.strip().lower() or "generic"
    parts = [policy_version, account_id or "", *files]
    if normalized_type != "generic":
        parts.append(f"type:{normalized_type}")
    key = "\n".join(parts)
    return "frd_" + hashlib.sha256(key.encode()).hexdigest()[:40]


def fraud_stage_record(
    *,
    case: CaseRef,
    artifacts: list[ArtifactRef],
    stage: FraudPreCheckStage | FraudPostVerifyStage | FraudScanStage,
    pipeline_id: str,
    stage_index: int,
    ordered: list[FraudInspectFileOutput],
    reused_from: tuple[int, str] | None = None,
) -> PipelineStageRecord:
    policy_version = ordered[0].policy_version
    resolved_doc_type = ordered[0].document_type
    analysis_id = _fraud_analysis_id(
        case.account_id, policy_version, artifacts, document_type=stage.document_type
    )

    findings: list[FraudFinding] = []
    previews: list[ArtifactRef] = []
    review_codes: set[str] = set()
    severity: FraudSeverity = "clean"
    risk_score = 0
    requires_four_eyes = False
    incomplete_coverage = False

    deferred = any(item.evidence_ref for item in ordered)
    for item in ordered:
        if not deferred:
            findings.extend(item.findings)
            previews.extend(item.previews)
        review_codes.update(item.review_codes)
        if _SEVERITY_RANK[item.severity] > _SEVERITY_RANK[severity]:
            severity = item.severity
        risk_score = max(risk_score, item.risk_score)
        requires_four_eyes = requires_four_eyes or item.requires_review
        incomplete_coverage = incomplete_coverage or item.incomplete_page_coverage

    decision_band = "four_eyes_review" if requires_four_eyes else "auto_pass"
    score_breakdown = {
        "policy_version": policy_version,
        "document_type": resolved_doc_type,
        "decision_band": decision_band,
        "review_codes": sorted(review_codes),
        "final_score": risk_score,
    }
    output: dict[str, Any] = {
        "contract_version": CONTRACT_VERSION,
        "analysis_id": analysis_id,
        "risk_score": risk_score,
        "severity": severity,
        "requires_four_eyes": requires_four_eyes,
        "incomplete_page_coverage": incomplete_coverage,
        "document_type": resolved_doc_type,
        "policy_version": policy_version,
        "decision_band": decision_band,
        "score_breakdown": score_breakdown,
        "source_filenames": [ref.storage_key.rsplit("/", 1)[-1] for ref in artifacts],
        "findings": [f.model_dump(mode="json") for f in findings],
        "generated_artifacts": [p.model_dump(mode="json") for p in previews],
        "reused_inspection": reused_from is not None,
    }
    if reused_from is not None:
        output["reused_from_stage_index"] = reused_from[0]
        output["reused_from_stage_kind"] = reused_from[1]
    return PipelineStageRecord(
        pipeline_id=pipeline_id,
        case_id=case.case_id,
        account_id=case.account_id,
        stage_index=stage_index,
        stage_kind=stage.kind,
        analysis_id=analysis_id,
        risk_score=risk_score,
        severity=severity,
        requires_four_eyes=requires_four_eyes,
        output=output,
        generated_artifacts=previews,
        fraud_files=ordered if deferred else [],
    )


async def restore_fraud_evidence(
    record: PipelineStageRecord, storage: CaseArtifactStorage
) -> PipelineStageRecord:
    """Restore evidence in case order only in the regular persistence task."""
    remaining = _MAX_STORED_EVIDENCE_PER_STAGE
    findings: list[dict[str, Any]] = []
    previews: list[ArtifactRef] = []
    for item in record.fraud_files:
        evidence: FraudEvidence = item
        if ref := item.evidence_ref:
            data = await storage.get(
                ref.storage_key(item.source_artifact_id),
                bucket=ref.bucket,
                max_bytes=min(remaining, MAX_FRAUD_EVIDENCE_BYTES),
            )
            remaining -= len(data)
            if hashlib.sha256(data).hexdigest() != ref.sha256:
                raise ValueError("Fraud evidence digest mismatch.")
            evidence = FraudEvidence.model_validate_json(data)
        _validate_evidence(item.source_artifact_id, evidence)
        findings.extend(f.model_dump(mode="json") for f in evidence.findings)
        previews.extend(evidence.previews)
    output = {
        **record.output,
        "findings": findings,
        "generated_artifacts": [p.model_dump(mode="json") for p in previews],
    }
    return record.model_copy(
        update={"output": output, "generated_artifacts": previews, "fraud_files": []}
    )
