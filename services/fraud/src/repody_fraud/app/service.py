"""Orchestration use cases for standalone, pre-check, and post-verify Fraud Shield passes."""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any

from repody_common.contracts import (
    ArtifactRef,
    FraudFinding,
    FraudPostVerifyInput,
    FraudPostVerifyOutput,
    FraudPreCheckInput,
    FraudPreCheckOutput,
    FraudScanInput,
    FraudScanOutput,
    FraudSeverity,
    IdpDocumentContext,
)
from repody_common.ids import new_id
from repody_fraud.app.corroboration import corroborate_and_elevate
from repody_fraud.app.ports import ArtifactStorage, FraudStore
from repody_fraud.app.scoring import score_findings
from repody_fraud.detectors.c2pa_provenance import analyze_c2pa_for_document
from repody_fraud.detectors.cross_field import analyze_cross_field
from repody_fraud.detectors.fingerprint import compute_page_hashes, compute_pdq_bits
from repody_fraud.detectors.ingest import NormalizedDocument, PdfTextBlock, normalize_document
from repody_fraud.detectors.pdf_fonts import analyze_pdf_fonts
from repody_fraud.detectors.pdf_revision_diff import analyze_pdf_revision_diff
from repody_fraud.detectors.pdf_signatures import analyze_pdf_signatures
from repody_fraud.detectors.pdf_structure import (
    analyze_pdf_structure,
    compute_pdf_object_graph_hash,
)
from repody_fraud.detectors.pdf_text_mismatch import analyze_pdf_text_mismatch
from repody_fraud.detectors.pdf_xobjects import analyze_pdf_xobjects
from repody_fraud.detectors.visual_classical import analyze_visual_classical
from repody_fraud.schemas.analyses import (
    AnalysisMode,
    AnalysisResponse,
    DetectorResult,
    FingerprintMatch,
    FraudAnalysisListResponse,
    GeneratedEvidence,
    PageFingerprint,
    evidence_storage_prefix,
)
from repody_fraud.schemas.errors import NotFoundError, ValidationError
from repody_fraud.schemas.policy import (
    DocumentType,
    FraudPolicy,
    ScoreBreakdown,
    normalize_locale,
    resolve_document_type,
)
from repody_fraud.settings import get_settings

_INCOMPLETE_PAGE_COVERAGE = "INCOMPLETE_PAGE_COVERAGE"


def _stage_analysis_id(stage_id: str | None, prefix: str) -> str:
    if not stage_id:
        return new_id("frd")
    return "frd_" + hashlib.sha256(f"{prefix}:{stage_id}".encode()).hexdigest()


def _record_page_coverage(doc: NormalizedDocument, warnings: list[FraudFinding]) -> None:
    inspected_pages = len(doc.pages_rgb)
    if inspected_pages < doc.page_count:
        warnings.append(
            FraudFinding(
                detector="scan_coverage",
                tier=1,
                code=_INCOMPLETE_PAGE_COVERAGE,
                severity="low",
                title="Page inspection was limited",
                source_artifact_id=doc.artifact.artifact_id,
                detail=(
                    f"{doc.artifact.storage_key.rsplit('/', 1)[-1]}: "
                    f"page-level checks inspected {inspected_pages} of {doc.page_count} pages."
                ),
                signal_class="contextual",
                signal_family="scan_coverage",
                evidence_data={
                    "source_artifact_id": doc.artifact.artifact_id,
                    "inspected_pages": inspected_pages,
                    "total_pages": doc.page_count,
                },
            )
        )


def _score_scan(
    findings: list[FraudFinding],
    text_by_source: dict[str, list[PdfTextBlock]],
    coverage_warnings: list[FraudFinding],
    policy: FraudPolicy,
) -> tuple[list[FraudFinding], int, FraudSeverity, bool, bool, ScoreBreakdown]:
    findings, has_colocation = corroborate_and_elevate(findings, text_by_source)
    score, severity, short_circuit, four_eyes, breakdown = score_findings(
        findings, policy=policy, has_colocation=has_colocation
    )
    if coverage_warnings and not four_eyes:
        four_eyes = True
        breakdown = breakdown.model_copy(update={"decision_band": "four_eyes_review"})
    return findings + coverage_warnings, score, severity, short_circuit, four_eyes, breakdown


def _standalone_sources(
    analysis_id: str,
    files: list[tuple[str, bytes, str]],
    max_upload_bytes: int,
) -> list[tuple[ArtifactRef, bytes]]:
    sources: list[tuple[ArtifactRef, bytes]] = []
    for idx, (file_name, raw, mime_type) in enumerate(files):
        if not raw:
            raise ValidationError(f"{file_name} is empty.")
        if len(raw) > max_upload_bytes:
            raise ValidationError(f"{file_name} exceeds maximum upload size.")
        sources.append(
            (
                ArtifactRef(
                    artifact_id=new_id("src"),
                    module="fraud",
                    kind="source_document",
                    storage_key=f"fraud/{analysis_id}/source-{idx}-{file_name}",
                    sha256=hashlib.sha256(raw).hexdigest(),
                    mime_type=mime_type,
                    byte_size=len(raw),
                ),
                raw,
            )
        )
    return sources


def _findings_for_source(
    findings: list[FraudFinding], source_artifact_id: str
) -> list[FraudFinding]:
    return [
        finding.model_copy(update={"source_artifact_id": source_artifact_id})
        for finding in findings
    ]


def _sanitize_document_context(
    raw_context: dict[str, IdpDocumentContext],
) -> dict[str, IdpDocumentContext]:
    return {
        key: ctx.model_copy(update={"locale": normalize_locale(ctx.locale)})
        for key, ctx in raw_context.items()
    }


def _standalone_document_context(
    extracted_data: dict[str, Any] | None,
    *,
    doc_type: DocumentType,
    locale: str | None,
) -> dict[str, IdpDocumentContext]:
    normalized_locale = normalize_locale(locale)
    if normalized_locale is None:
        return {}
    entry = IdpDocumentContext(
        document_type=doc_type if doc_type != "generic" else None,
        locale=normalized_locale,
    )
    if extracted_data:
        non_none = [value for value in extracted_data.values() if value is not None]
        if non_none and all(isinstance(value, dict) for value in non_none):
            return {key: entry for key, value in extracted_data.items() if isinstance(value, dict)}
    label = doc_type if doc_type != "generic" else "document"
    return {label: entry}


def _post_verify_document_type(payload: FraudPostVerifyInput) -> DocumentType:
    explicit = resolve_document_type(payload.document_type)
    if explicit != "generic":
        return explicit
    if (
        not payload.extracted_data
        or payload.document_context.keys() != payload.extracted_data.keys()
    ):
        return "generic"
    observed: set[DocumentType] = {
        resolve_document_type(context.document_type)
        for context in payload.document_context.values()
    }
    return observed.pop() if len(observed) == 1 else "generic"


def _compute_doc_fingerprints(
    doc: NormalizedDocument,
    object_graph_hash: str | None,
) -> list[PageFingerprint]:
    """Compute 64-bit pHash/dHash and 256-bit DCT PDQ bitstrings from Stage-0 RGB pages."""
    fingerprints: list[PageFingerprint] = []
    for page_num, rgb in enumerate(doc.pages_rgb, start=1):
        base = compute_page_hashes(rgb, page=page_num)
        pdq_bits = compute_pdq_bits(rgb)
        fingerprints.append(
            base.model_copy(
                update={
                    "pdq_bits": pdq_bits,
                    "object_graph_hash": object_graph_hash if page_num == 1 else None,
                }
            )
        )
    return fingerprints


def _build_template_reuse_finding(
    doc: NormalizedDocument,
    fp: PageFingerprint,
    match: FingerprintMatch,
) -> FraudFinding:
    """Describe exact resubmissions and similar layouts without inferring tampering."""
    prior_label = match.prior_case_id or match.prior_analysis_id
    is_exact = bool(match.prior_sha256 and match.prior_sha256.lower() == doc.sha256.lower())
    evidence_data: dict[str, Any] = {
        "kind": "template_reuse",
        "match_type": "exact_resubmission" if is_exact else "similar_template",
        "prior_case_id": match.prior_case_id,
        "prior_analysis_id": match.prior_analysis_id,
        "prior_page": match.page,
        "hamming_distance": match.hamming_distance,
        "pdq_hamming_distance": match.pdq_hamming_distance,
        "object_graph_match": match.object_graph_match,
    }
    if is_exact:
        return FraudFinding(
            detector="fingerprint",
            tier=1,
            code="TEMPLATE_REUSE_DETECTED",
            severity="medium",
            signal_class="contextual",
            signal_family="template_reuse",
            confidence=0.55,
            title="Exact duplicate document resubmitted across cases",
            detail=(
                f"Page {fp.page} is byte-identical (SHA-256 match) to prior case '{prior_label}' "
                f"(Hamming distance={match.hamming_distance})."
            ),
            page=fp.page,
            evidence_data=evidence_data,
        )

    return FraudFinding(
        detector="fingerprint",
        tier=1,
        code="TEMPLATE_REUSE_DETECTED",
        severity="medium",
        signal_class="contextual",
        signal_family="template_reuse",
        confidence=0.55,
        title="Document shares a template with a prior submission",
        detail=(
            f"Page {fp.page} differs in SHA-256 from prior case '{prior_label}' but matches its "
            f"visual/structural template (pHash distance={match.hamming_distance}"
            f"{f', PDQ distance={match.pdq_hamming_distance}' if match.pdq_hamming_distance is not None else ''}"
            f"{', PDF object-graph match' if match.object_graph_match else ''})."
        ),
        page=fp.page,
        evidence_data=evidence_data,
    )


def _run_stage1_detectors_sync(
    doc: NormalizedDocument,
    policy: FraudPolicy,
    *,
    max_pages: int,
    trust_store_pem_path: str | None,
    enable_ocr_diff: bool,
) -> tuple[list[FraudFinding], DetectorResult | None, list[PageFingerprint]]:
    """Run Tier-1 detectors sequentially on a single worker thread to cap PDF parser RSS."""
    findings: list[FraudFinding] = []
    diff_result: DetectorResult | None = None
    object_graph_hash: str | None = None

    if doc.is_pdf:
        findings.extend(
            analyze_pdf_structure(
                doc.raw_bytes,
                document_type=policy.document_type,
                allowed_producers=policy.allowed_producers,
            )
        )
        font_findings = analyze_pdf_fonts(doc.raw_bytes, document=doc, max_pages=max_pages)
        findings.extend(font_findings)
        findings.extend(
            analyze_pdf_xobjects(
                doc,
                max_pages=max_pages,
                allowed_producers=policy.allowed_producers,
            )
        )
        findings.extend(
            analyze_pdf_text_mismatch(
                doc,
                max_pages=max_pages,
                enable_ocr_diff=enable_ocr_diff,
                has_font_anomaly=bool(font_findings),
            )
        )
        findings.extend(
            analyze_pdf_signatures(
                doc.raw_bytes,
                trust_store_pem_path=trust_store_pem_path,
                revision_ends=doc.pdf_revision_ends,
            )
        )
        findings.extend(analyze_c2pa_for_document(doc))
        diff_result = analyze_pdf_revision_diff(doc.raw_bytes, max_pages=max_pages)
        object_graph_hash = compute_pdf_object_graph_hash(doc.raw_bytes)
    else:
        findings.extend(analyze_c2pa_for_document(doc))

    fingerprints = _compute_doc_fingerprints(doc, object_graph_hash)
    return findings, diff_result, fingerprints


class FraudService:
    """Runs single-pass Stage 0 and Tier 1-3 forensic engines with calibrated banking scoring."""

    def __init__(
        self,
        store: FraudStore,
        storage: ArtifactStorage,
        *,
        trust_store_pem_path: str | None = None,
        enable_ocr_diff: bool | None = None,
    ) -> None:
        self._store = store
        self._storage = storage
        settings = get_settings()
        self._trust_store_pem_path = (
            trust_store_pem_path
            if trust_store_pem_path is not None
            else settings.trust_store_pem_path
        )
        self._enable_ocr_diff = (
            enable_ocr_diff if enable_ocr_diff is not None else settings.enable_ocr_diff
        )

    async def _persist_artifact(
        self,
        analysis_id: str,
        item: GeneratedEvidence,
        *,
        source_artifact_id: str,
        page: int | None,
    ) -> ArtifactRef:
        art_id = new_id("art")
        key = f"{evidence_storage_prefix(analysis_id)}{art_id}-{item.file_name}"
        await self._storage.put_bytes(key, item.data, item.mime_type)
        return ArtifactRef(
            artifact_id=art_id,
            module="fraud",
            kind=item.kind,
            storage_key=key,
            bucket=get_settings().s3_bucket,
            sha256=hashlib.sha256(item.data).hexdigest(),
            mime_type=item.mime_type,
            byte_size=len(item.data),
            source_artifact_id=source_artifact_id,
            page=page,
        )

    async def _normalize_and_persist_previews(
        self,
        analysis_id: str,
        artifact_ref: ArtifactRef,
        data: bytes,
    ) -> tuple[NormalizedDocument, list[ArtifactRef]]:
        settings = get_settings()
        doc = await asyncio.to_thread(
            normalize_document,
            artifact_ref,
            data,
            max_pages=settings.max_pages,
            max_pixels_per_page=settings.max_pixels_per_page,
        )
        preview_refs: list[ArtifactRef] = []
        for page, preview in enumerate(doc.page_previews, start=1):
            preview_refs.append(
                await self._persist_artifact(
                    analysis_id,
                    preview,
                    source_artifact_id=artifact_ref.artifact_id,
                    page=page,
                )
            )
        return doc, preview_refs

    async def _persist_evidence(
        self,
        analysis_id: str,
        source_artifact_id: str,
        result: DetectorResult,
    ) -> tuple[list[FraudFinding], list[ArtifactRef]]:
        findings = list(result.findings)
        artifacts: list[ArtifactRef] = []

        for finding_idx, item in result.evidence:
            finding = findings[finding_idx] if 0 <= finding_idx < len(findings) else None
            ref = await self._persist_artifact(
                analysis_id,
                item,
                source_artifact_id=source_artifact_id,
                page=finding.page if finding is not None else None,
            )
            artifacts.append(ref)
            if finding is not None:
                findings[finding_idx] = finding.model_copy(
                    update={"evidence_artifact_id": ref.artifact_id}
                )

        return findings, artifacts

    async def _check_template_reuse(
        self,
        doc: NormalizedDocument,
        fingerprints: list[PageFingerprint],
        *,
        case_id: str | None,
        account_id: str | None,
    ) -> list[FraudFinding]:
        settings = get_settings()
        findings: list[FraudFinding] = []
        matched_prior: set[str] = set()
        for fp in fingerprints:
            matches = await self._store.find_similar_fingerprints(
                phash_bits=fp.phash_bits,
                account=account_id,
                max_distance=settings.phash_max_hamming_distance,
                exclude_case_id=case_id,
                pdq_bits=fp.pdq_bits,
                object_graph_hash=fp.object_graph_hash,
            )
            for match in matches:
                prior_label = match.prior_case_id or match.prior_analysis_id
                if prior_label in matched_prior:
                    continue
                matched_prior.add(prior_label)
                findings.append(_build_template_reuse_finding(doc, fp, match))
        return findings

    async def _run_stage1_for_doc(
        self,
        *,
        analysis_id: str,
        case_id: str | None,
        account_id: str | None,
        doc: NormalizedDocument,
        policy: FraudPolicy,
    ) -> tuple[list[FraudFinding], list[ArtifactRef], list[PageFingerprint]]:
        settings = get_settings()
        findings, diff_result, fingerprints = await asyncio.to_thread(
            _run_stage1_detectors_sync,
            doc,
            policy,
            max_pages=settings.max_pages,
            trust_store_pem_path=self._trust_store_pem_path,
            enable_ocr_diff=self._enable_ocr_diff,
        )
        artifacts: list[ArtifactRef] = []
        if diff_result is not None:
            diff_findings, diff_artifacts = await self._persist_evidence(
                analysis_id, doc.artifact.artifact_id, diff_result
            )
            findings.extend(diff_findings)
            artifacts.extend(diff_artifacts)

        findings.extend(
            await self._check_template_reuse(
                doc,
                fingerprints,
                case_id=case_id,
                account_id=account_id,
            )
        )
        return _findings_for_source(findings, doc.artifact.artifact_id), artifacts, fingerprints

    async def _run_stage3_for_doc(
        self,
        *,
        analysis_id: str,
        doc: NormalizedDocument,
    ) -> tuple[list[FraudFinding], list[ArtifactRef]]:
        settings = get_settings()
        result = await asyncio.to_thread(
            analyze_visual_classical,
            doc,
            max_pages=settings.max_pages,
        )
        source_id = doc.artifact.artifact_id
        findings, artifacts = await self._persist_evidence(analysis_id, source_id, result)
        return _findings_for_source(findings, source_id), artifacts

    async def _download_verified(
        self, artifacts: list[ArtifactRef]
    ) -> list[tuple[ArtifactRef, bytes]]:
        blobs: list[tuple[ArtifactRef, bytes]] = []
        remaining = get_settings().max_upload_bytes
        for ref in artifacts:
            if ref.kind != "source_document":
                continue
            if ref.byte_size > remaining:
                raise ValidationError("Pipeline documents exceed the total upload size limit.")
            try:
                raw = await self._storage.get_bytes(
                    ref.storage_key, bucket=ref.bucket, max_bytes=remaining
                )
            except ValueError as exc:
                raise ValidationError(
                    "A pipeline document is outside the permitted storage limits."
                ) from exc
            remaining -= len(raw)
            if hashlib.sha256(raw).hexdigest().lower() != ref.sha256.lower():
                raise ValidationError(f"Artifact {ref.artifact_id} SHA-256 mismatch.")
            blobs.append((ref, raw))
        return blobs

    async def _analyze(
        self,
        *,
        analysis_id: str,
        account_id: str | None,
        case_id: str | None,
        mode: AnalysisMode,
        document_type: DocumentType,
        blobs: list[tuple[ArtifactRef, bytes]],
        source_filenames: list[str],
        extracted_data: dict[str, Any] | None = None,
        document_context: dict[str, IdpDocumentContext] | None = None,
    ) -> AnalysisResponse:
        policy = await self._store.get_policy(account_id=account_id, document_type=document_type)
        single_source_id = blobs[0][0].artifact_id if len(blobs) == 1 else None
        findings = (
            analyze_cross_field(
                extracted_data,
                document_type=policy.document_type,
                policy=policy,
                document_context=document_context,
                single_source_artifact_id=single_source_id,
            )
            if extracted_data
            else []
        )
        coverage_warnings: list[FraudFinding] = []
        generated: list[ArtifactRef] = []
        text_by_source: dict[str, list[PdfTextBlock]] = {}
        pending_fingerprints: list[tuple[str, list[PageFingerprint]]] = []

        for ref, raw in blobs:
            doc, previews = await self._normalize_and_persist_previews(analysis_id, ref, raw)
            _record_page_coverage(doc, coverage_warnings)
            generated.extend(previews)
            text_by_source[ref.artifact_id] = doc.pdf_text_blocks

            if mode != "post_verify":
                pre_findings, pre_evidence, fingerprints = await self._run_stage1_for_doc(
                    analysis_id=analysis_id,
                    case_id=case_id,
                    account_id=account_id,
                    doc=doc,
                    policy=policy,
                )
                findings.extend(pre_findings)
                generated.extend(pre_evidence)
                if fingerprints:
                    pending_fingerprints.append((doc.sha256, fingerprints))

            if mode != "pre_check":
                visual_findings, visual_evidence = await self._run_stage3_for_doc(
                    analysis_id=analysis_id,
                    doc=doc,
                )
                findings.extend(visual_findings)
                generated.extend(visual_evidence)

        findings, score, severity, short_circuit, four_eyes, breakdown = _score_scan(
            findings, text_by_source, coverage_warnings, policy
        )
        if document_context:
            breakdown = breakdown.model_copy(update={"document_context": document_context})

        return await self._store.save_analysis(
            analysis_id=analysis_id,
            case_id=case_id,
            account_id=account_id,
            mode=mode,
            risk_score=score,
            severity=severity,
            short_circuit_recommended=short_circuit,
            requires_four_eyes=four_eyes,
            findings=findings,
            generated_artifacts=generated,
            source_filenames=source_filenames,
            explanation=None,
            score_breakdown=breakdown,
            fingerprint_batches=pending_fingerprints,
        )

    async def run_pre_check(self, payload: FraudPreCheckInput) -> FraudPreCheckOutput:
        """Inspect each source with Tier-1 forensics before recommending a case decision."""
        case = payload.case
        analysis_id = _stage_analysis_id(payload.stage_id, "pre")
        report = (
            await self._store.get_analysis(analysis_id, account=case.account_id)
            if payload.stage_id
            else None
        )
        if report is None:
            blobs = await self._download_verified(payload.artifacts or case.artifacts)
            if not blobs:
                raise ValidationError("Fraud pre-check requires a source document.")
            report = await self._analyze(
                analysis_id=analysis_id,
                account_id=case.account_id,
                case_id=case.case_id,
                mode="pre_check",
                document_type=resolve_document_type(payload.document_type),
                blobs=blobs,
                source_filenames=[ref.storage_key.rsplit("/", 1)[-1] for ref, _ in blobs],
            )
        return FraudPreCheckOutput(
            analysis_id=report.id,
            risk_score=report.risk_score,
            severity=report.severity,
            short_circuit_recommended=report.short_circuit_recommended,
            incomplete_page_coverage=any(
                finding.code == _INCOMPLETE_PAGE_COVERAGE for finding in report.findings
            ),
            document_type=report.document_type,
            policy_version=report.policy_version,
            decision_band=report.decision_band,
            score_breakdown=(
                report.score_breakdown.model_dump(mode="json")
                if report.score_breakdown is not None
                else None
            ),
            source_filenames=list(report.source_filenames),
            findings=report.findings,
            generated_artifacts=report.generated_artifacts,
        )

    async def run_post_verify(self, payload: FraudPostVerifyInput) -> FraudPostVerifyOutput:
        """Run semantic and visual checks after IDP extraction."""
        case = payload.case
        artifacts = payload.artifacts or case.artifacts
        if not payload.extracted_data and not any(
            ref.kind == "source_document" for ref in artifacts
        ):
            raise ValidationError("Fraud post-verify requires a source document or extracted data.")

        analysis_id = _stage_analysis_id(payload.stage_id, "post")
        report = (
            await self._store.get_analysis(analysis_id, account=case.account_id)
            if payload.stage_id
            else None
        )
        if report is None:
            blobs = await self._download_verified(artifacts)
            report = await self._analyze(
                analysis_id=analysis_id,
                account_id=case.account_id,
                case_id=case.case_id,
                mode="post_verify",
                document_type=_post_verify_document_type(payload),
                blobs=blobs,
                source_filenames=[ref.storage_key.rsplit("/", 1)[-1] for ref, _ in blobs],
                extracted_data=payload.extracted_data,
                document_context=_sanitize_document_context(payload.document_context),
            )
        return FraudPostVerifyOutput(
            analysis_id=report.id,
            risk_score=report.risk_score,
            severity=report.severity,
            requires_four_eyes=report.requires_four_eyes,
            incomplete_page_coverage=any(
                finding.code == _INCOMPLETE_PAGE_COVERAGE for finding in report.findings
            ),
            document_type=report.document_type,
            policy_version=report.policy_version,
            decision_band=report.decision_band,
            score_breakdown=(
                report.score_breakdown.model_dump(mode="json")
                if report.score_breakdown is not None
                else None
            ),
            source_filenames=list(report.source_filenames),
            findings=report.findings,
            generated_artifacts=report.generated_artifacts,
        )

    async def run_scan(self, payload: FraudScanInput) -> FraudScanOutput:
        """Run a full single-pass Tier 1-3 forensic scan orchestrated by Core."""
        case = payload.case
        artifacts = payload.artifacts or case.artifacts
        has_sources = any(ref.kind == "source_document" for ref in artifacts)
        if not has_sources and not payload.extracted_data:
            raise ValidationError("Fraud scan requires a source document or extracted data.")

        analysis_id = _stage_analysis_id(payload.stage_id, "scan")
        report = (
            await self._store.get_analysis(analysis_id, account=case.account_id)
            if payload.stage_id
            else None
        )
        if report is None:
            blobs = await self._download_verified(artifacts)
            doc_type = resolve_document_type(payload.document_type)
            context = (
                _sanitize_document_context(payload.document_context)
                if payload.document_context
                else _standalone_document_context(
                    payload.extracted_data or None,
                    doc_type=doc_type,
                    locale=payload.locale,
                )
            )
            report = await self._analyze(
                analysis_id=analysis_id,
                account_id=case.account_id,
                case_id=case.case_id,
                mode="standalone",
                document_type=doc_type,
                blobs=blobs,
                source_filenames=[ref.storage_key.rsplit("/", 1)[-1] for ref, _ in blobs],
                extracted_data=payload.extracted_data or None,
                document_context=context or None,
            )
        return FraudScanOutput(
            analysis_id=report.id,
            risk_score=report.risk_score,
            severity=report.severity,
            short_circuit_recommended=report.short_circuit_recommended,
            requires_four_eyes=report.requires_four_eyes,
            incomplete_page_coverage=any(
                finding.code == _INCOMPLETE_PAGE_COVERAGE for finding in report.findings
            ),
            document_type=report.document_type,
            policy_version=report.policy_version,
            decision_band=report.decision_band,
            score_breakdown=(
                report.score_breakdown.model_dump(mode="json")
                if report.score_breakdown is not None
                else None
            ),
            source_filenames=list(report.source_filenames),
            findings=report.findings,
            generated_artifacts=report.generated_artifacts,
        )

    async def run_standalone_analysis(
        self,
        *,
        files: list[tuple[str, bytes, str]],
        extracted_data: dict[str, Any] | None,
        account_id: str | None,
        case_id: str | None = None,
        document_type: str = "generic",
        locale: str | None = None,
        analysis_id: str | None = None,
    ) -> AnalysisResponse:
        """Run the full set of checks for standalone scans."""
        if not files and not extracted_data:
            raise ValidationError("Provide at least one file or extracted_data JSON.")

        analysis_id = analysis_id or new_id("frd")
        doc_type = resolve_document_type(document_type)
        return await self._analyze(
            analysis_id=analysis_id,
            account_id=account_id,
            case_id=case_id or new_id("case"),
            mode="standalone",
            document_type=doc_type,
            blobs=_standalone_sources(analysis_id, files, get_settings().max_upload_bytes),
            source_filenames=[filename for filename, _, _ in files],
            extracted_data=extracted_data,
            document_context=_standalone_document_context(
                extracted_data, doc_type=doc_type, locale=locale
            ),
        )

    async def list_analyses(
        self,
        *,
        account_id: str | None,
        severity: FraudSeverity | None = None,
        q: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> FraudAnalysisListResponse:
        """List Fraud Shield analyses visible to ``account_id`` ordered newest first."""
        clean_q = q.strip() if q and q.strip() else None
        return await self._store.list_analyses(
            account=account_id,
            severity=severity,
            q=clean_q,
            limit=limit,
            offset=offset,
        )

    async def get_analysis(
        self,
        analysis_id: str,
        *,
        account_id: str | None,
    ) -> AnalysisResponse:
        """Retrieve a Fraud Shield analysis scoped to ``account_id``."""
        record = await self._store.get_analysis(analysis_id, account=account_id)
        if record is None:
            raise NotFoundError(f"Analysis {analysis_id} was not found.")
        return record

    async def get_artifact_bytes(
        self,
        analysis_id: str,
        artifact_id: str,
        *,
        account_id: str | None,
    ) -> tuple[bytes, str]:
        """Download a generated forensic heatmap/diff/preview artifact for ``analysis_id``."""
        record = await self.get_analysis(analysis_id, account_id=account_id)
        target = next((a for a in record.generated_artifacts if a.artifact_id == artifact_id), None)
        if target is None:
            raise NotFoundError(f"Artifact {artifact_id} was not found.")
        return await self._storage.get_bytes(target.storage_key), target.mime_type
