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
    FraudSeverity,
    IdpDocumentContext,
)
from repody_common.ids import new_id
from repody_common.ports import VisualExplainer
from repody_fraud.app.corroboration import corroborate_and_elevate
from repody_fraud.app.ports import (
    ArtifactStorage,
    FraudStore,
    GenAiDetector,
    VisualTamperingDetector,
)
from repody_fraud.app.scoring import score_findings
from repody_fraud.detectors.c2pa_provenance import analyze_c2pa_for_document
from repody_fraud.detectors.cross_field import analyze_cross_field
from repody_fraud.detectors.evidence import crop_hotspot_and_reference
from repody_fraud.detectors.fingerprint import compute_page_hashes, compute_pdq_bits
from repody_fraud.detectors.genai_detector import analyze_genai_spectral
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
    normalize_locale,
    resolve_document_type,
)
from repody_fraud.settings import get_settings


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


def _select_hotspot_crop(
    severe_findings: list[FraudFinding],
    docs: list[NormalizedDocument],
) -> tuple[bytes, bytes | None] | None:
    """Build a magnified hotspot and a nearby comparison crop for the top finding."""
    for finding in severe_findings:
        if finding.bbox is None or finding.page is None or finding.page < 1:
            continue
        page_idx = finding.page - 1
        for doc in docs:
            if page_idx < len(doc.pages_rgb):
                return crop_hotspot_and_reference(doc.pages_rgb[page_idx], finding.bbox)
    return None


class FraudService:
    """Runs single-pass Stage 0 and Tier 1-3 forensic engines with calibrated banking scoring."""

    def __init__(
        self,
        store: FraudStore,
        storage: ArtifactStorage,
        *,
        neural_detector: VisualTamperingDetector | None = None,
        tampering_detector: VisualTamperingDetector | None = None,
        genai_detector: GenAiDetector | None = None,
        explainer: VisualExplainer | None = None,
        trust_store_pem_path: str | None = None,
        enable_ocr_diff: bool | None = None,
    ) -> None:
        self._store = store
        self._storage = storage
        settings = get_settings()
        self._tampering = tampering_detector if tampering_detector is not None else neural_detector
        self._genai: GenAiDetector | None = genai_detector
        self._explainer = explainer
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
    ) -> ArtifactRef:
        art_id = new_id("art")
        key = f"{evidence_storage_prefix(analysis_id)}{art_id}-{item.file_name}"
        await self._storage.put_bytes(key, item.data, item.mime_type)
        return ArtifactRef(
            artifact_id=art_id,
            module="fraud",
            kind=item.kind,
            storage_key=key,
            sha256=hashlib.sha256(item.data).hexdigest(),
            mime_type=item.mime_type,
            byte_size=len(item.data),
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
        for preview in doc.page_previews:
            preview_refs.append(await self._persist_artifact(analysis_id, preview))
        return doc, preview_refs

    async def _persist_evidence(
        self,
        analysis_id: str,
        result: DetectorResult,
        evidence_bytes: list[bytes],
    ) -> tuple[list[FraudFinding], list[ArtifactRef]]:
        findings = list(result.findings)
        artifacts: list[ArtifactRef] = []

        for finding_idx, item in result.evidence:
            ref = await self._persist_artifact(analysis_id, item)
            evidence_bytes.append(item.data)
            artifacts.append(ref)
            if 0 <= finding_idx < len(findings):
                findings[finding_idx] = findings[finding_idx].model_copy(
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
        evidence_bytes: list[bytes],
    ) -> tuple[list[FraudFinding], list[ArtifactRef], list[PageFingerprint]]:
        settings = get_settings()
        findings: list[FraudFinding] = []
        artifacts: list[ArtifactRef] = []
        object_graph_hash: str | None = None

        if doc.is_pdf:
            (
                list_results,
                diff_result,
                spectral_result,
                object_graph_hash,
            ) = await asyncio.gather(
                asyncio.gather(
                    asyncio.to_thread(
                        analyze_pdf_structure,
                        doc.raw_bytes,
                        document_type=policy.document_type,
                        allowed_producers=policy.allowed_producers,
                    ),
                    asyncio.to_thread(
                        analyze_pdf_fonts,
                        doc.raw_bytes,
                        document=doc,
                        max_pages=settings.max_pages,
                    ),
                    asyncio.to_thread(analyze_pdf_xobjects, doc, max_pages=settings.max_pages),
                    asyncio.to_thread(
                        analyze_pdf_text_mismatch,
                        doc,
                        max_pages=settings.max_pages,
                        enable_ocr_diff=self._enable_ocr_diff,
                    ),
                    asyncio.to_thread(
                        analyze_pdf_signatures,
                        doc.raw_bytes,
                        trust_store_pem_path=self._trust_store_pem_path,
                    ),
                    asyncio.to_thread(analyze_c2pa_for_document, doc),
                ),
                asyncio.to_thread(
                    analyze_pdf_revision_diff,
                    doc.raw_bytes,
                    max_pages=settings.max_pages,
                ),
                asyncio.to_thread(analyze_genai_spectral, doc, max_pages=settings.max_pages),
                asyncio.to_thread(compute_pdf_object_graph_hash, doc.raw_bytes),
            )
            for batch in list_results:
                findings.extend(batch)
            diff_findings, diff_artifacts = await self._persist_evidence(
                analysis_id, diff_result, evidence_bytes
            )
            findings.extend(diff_findings)
            artifacts.extend(diff_artifacts)
            findings.extend(spectral_result.findings)
        else:
            c2pa_findings, spectral_result = await asyncio.gather(
                asyncio.to_thread(analyze_c2pa_for_document, doc),
                asyncio.to_thread(analyze_genai_spectral, doc, max_pages=settings.max_pages),
            )
            findings.extend(c2pa_findings)
            findings.extend(spectral_result.findings)

        fingerprints = await asyncio.to_thread(_compute_doc_fingerprints, doc, object_graph_hash)
        findings.extend(
            await self._check_template_reuse(
                doc,
                fingerprints,
                case_id=case_id,
                account_id=account_id,
            )
        )
        return findings, artifacts, fingerprints

    async def _run_stage3_for_doc(
        self,
        *,
        analysis_id: str,
        doc: NormalizedDocument,
        policy: FraudPolicy,
        evidence_bytes: list[bytes],
    ) -> tuple[list[FraudFinding], list[ArtifactRef]]:
        settings = get_settings()
        tasks: list[Any] = [
            asyncio.to_thread(
                analyze_visual_classical,
                doc,
                max_pages=settings.max_pages,
                enable_mobile_kyc_spoof=policy.enable_mobile_kyc_spoof,
            )
        ]
        if self._tampering is not None and self._tampering.is_available():
            tasks.append(
                asyncio.to_thread(
                    self._tampering.analyze_document_sync,
                    doc,
                    max_pages=settings.max_pages,
                )
            )
        if self._genai is not None and self._genai.is_available():
            tasks.append(
                asyncio.to_thread(
                    self._genai.analyze_document_sync,
                    doc,
                    max_pages=settings.max_pages,
                )
            )

        results: list[DetectorResult] = list(await asyncio.gather(*tasks))
        merged_findings: list[FraudFinding] = []
        merged_evidence: list[tuple[int, GeneratedEvidence]] = []
        for res in results:
            offset = len(merged_findings)
            merged_findings.extend(res.findings)
            merged_evidence.extend((idx + offset, ev) for idx, ev in res.evidence)

        combined = DetectorResult(findings=merged_findings, evidence=merged_evidence)
        return await self._persist_evidence(analysis_id, combined, evidence_bytes)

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

    async def _maybe_explain(
        self,
        findings: list[FraudFinding],
        docs: list[NormalizedDocument],
        evidence_bytes: list[bytes],
    ) -> str | None:
        if self._explainer is None:
            return None
        severe = [f for f in findings if f.severity in ("high", "critical")]
        if not severe:
            return None
        cropped = await asyncio.to_thread(_select_hotspot_crop, severe, docs)
        if cropped is not None:
            hotspot_png, ref_png = cropped
            return await self._explainer.explain_region(
                hotspot_png,
                severe,
                reference_crop_png=ref_png,
            )
        if evidence_bytes:
            return await self._explainer.explain_region(evidence_bytes[0], severe)
        return None

    async def run_pre_check(self, payload: FraudPreCheckInput) -> FraudPreCheckOutput:
        """Run Stage-0 normalization and Tier-1 pre-extraction forensics with short-circuit."""
        analysis_id = new_id("frd")
        if payload.stage_id:
            analysis_id = "frd_" + hashlib.sha256(f"pre:{payload.stage_id}".encode()).hexdigest()
            existing = await self._store.get_analysis(analysis_id, account=payload.case.account_id)
            if existing is not None:
                return FraudPreCheckOutput(
                    analysis_id=analysis_id,
                    risk_score=existing.risk_score,
                    severity=existing.severity,
                    short_circuit_recommended=existing.short_circuit_recommended,
                    findings=existing.findings,
                    generated_artifacts=existing.generated_artifacts,
                )
        doc_type = resolve_document_type(payload.document_type)
        policy = await self._store.get_policy(
            account_id=payload.case.account_id,
            document_type=doc_type,
        )
        artifacts_in = payload.artifacts or payload.case.artifacts
        blobs = await self._download_verified(artifacts_in)
        if not blobs:
            raise ValidationError("Fraud pre-check requires a source document.")

        findings: list[FraudFinding] = []
        generated: list[ArtifactRef] = []
        evidence_bytes: list[bytes] = []
        all_text_blocks: list[PdfTextBlock] = []
        pending_fingerprints: list[tuple[str, list[PageFingerprint]]] = []

        for ref, raw in blobs:
            doc, preview_refs = await self._normalize_and_persist_previews(analysis_id, ref, raw)
            generated.extend(preview_refs)
            all_text_blocks.extend(doc.pdf_text_blocks)

            f_list, a_list, fps = await self._run_stage1_for_doc(
                analysis_id=analysis_id,
                case_id=payload.case.case_id,
                account_id=payload.case.account_id,
                doc=doc,
                policy=policy,
                evidence_bytes=evidence_bytes,
            )
            findings.extend(f_list)
            generated.extend(a_list)
            if fps:
                pending_fingerprints.append((doc.sha256, fps))

            # Early short-circuit check after Stage 1 completes on a document.
            _, _, stage1_short_circuit, _, _ = score_findings(findings, policy=policy)
            if stage1_short_circuit:
                break

        findings, has_colocation = corroborate_and_elevate(findings, all_text_blocks)
        score, severity, short_circuit, four_eyes, breakdown = score_findings(
            findings,
            policy=policy,
            has_colocation=has_colocation,
        )
        await self._store.save_analysis(
            analysis_id=analysis_id,
            case_id=payload.case.case_id,
            account_id=payload.case.account_id,
            mode="pre_check",
            risk_score=score,
            severity=severity,
            short_circuit_recommended=short_circuit,
            requires_four_eyes=four_eyes,
            findings=findings,
            generated_artifacts=generated,
            source_filenames=[ref.storage_key.rsplit("/", 1)[-1] for ref, _raw in blobs],
            explanation=None,
            score_breakdown=breakdown,
            fingerprint_batches=pending_fingerprints,
        )
        return FraudPreCheckOutput(
            analysis_id=analysis_id,
            risk_score=score,
            severity=severity,
            short_circuit_recommended=short_circuit,
            findings=findings,
            generated_artifacts=generated,
        )

    async def run_post_verify(self, payload: FraudPostVerifyInput) -> FraudPostVerifyOutput:
        """Run Tier-2 semantic checks and Tier-3 visual/neural localization after IDP extraction."""
        analysis_id = new_id("frd")
        if payload.stage_id:
            analysis_id = "frd_" + hashlib.sha256(f"post:{payload.stage_id}".encode()).hexdigest()
            existing = await self._store.get_analysis(analysis_id, account=payload.case.account_id)
            if existing is not None:
                return FraudPostVerifyOutput(
                    analysis_id=analysis_id,
                    risk_score=existing.risk_score,
                    severity=existing.severity,
                    requires_four_eyes=existing.requires_four_eyes,
                    findings=existing.findings,
                    generated_artifacts=existing.generated_artifacts,
                )
        doc_type = _post_verify_document_type(payload)
        sanitized_context = _sanitize_document_context(payload.document_context)
        policy = await self._store.get_policy(
            account_id=payload.case.account_id,
            document_type=doc_type,
        )
        artifacts_in = payload.artifacts or payload.case.artifacts
        blobs = await self._download_verified(artifacts_in)

        findings: list[FraudFinding] = list(
            analyze_cross_field(
                payload.extracted_data,
                document_type=policy.document_type,
                policy=policy,
                document_context=sanitized_context,
            )
        )
        generated: list[ArtifactRef] = []
        evidence_bytes: list[bytes] = []
        normalized_docs: list[NormalizedDocument] = []
        all_text_blocks: list[PdfTextBlock] = []

        for ref, raw in blobs:
            doc, preview_refs = await self._normalize_and_persist_previews(analysis_id, ref, raw)
            normalized_docs.append(doc)
            generated.extend(preview_refs)
            all_text_blocks.extend(doc.pdf_text_blocks)

            f_list, a_list = await self._run_stage3_for_doc(
                analysis_id=analysis_id,
                doc=doc,
                policy=policy,
                evidence_bytes=evidence_bytes,
            )
            findings.extend(f_list)
            generated.extend(a_list)

        findings, has_colocation = corroborate_and_elevate(findings, all_text_blocks)
        score, severity, short_circuit, four_eyes, breakdown = score_findings(
            findings,
            policy=policy,
            has_colocation=has_colocation,
        )
        if sanitized_context:
            breakdown = breakdown.model_copy(update={"document_context": sanitized_context})
        explanation = await self._maybe_explain(findings, normalized_docs, evidence_bytes)

        await self._store.save_analysis(
            analysis_id=analysis_id,
            case_id=payload.case.case_id,
            account_id=payload.case.account_id,
            mode="post_verify",
            risk_score=score,
            severity=severity,
            short_circuit_recommended=short_circuit,
            requires_four_eyes=four_eyes,
            findings=findings,
            generated_artifacts=generated,
            source_filenames=[ref.storage_key.rsplit("/", 1)[-1] for ref, _raw in blobs],
            explanation=explanation,
            score_breakdown=breakdown,
        )
        return FraudPostVerifyOutput(
            analysis_id=analysis_id,
            risk_score=score,
            severity=severity,
            requires_four_eyes=four_eyes,
            findings=findings,
            generated_artifacts=generated,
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
        """Execute single-pass Stage 0 + Tier 1 + 2 + 3 verification for standalone uploads."""
        if not files and not extracted_data:
            raise ValidationError("Provide at least one file or extracted_data JSON.")

        settings = get_settings()
        analysis_id = analysis_id or new_id("frd")
        effective_case = case_id or new_id("case")
        doc_type = resolve_document_type(document_type)
        policy = await self._store.get_policy(account_id=account_id, document_type=doc_type)
        standalone_context = _standalone_document_context(
            extracted_data, doc_type=doc_type, locale=locale
        )

        findings: list[FraudFinding] = []
        generated: list[ArtifactRef] = []
        evidence_bytes: list[bytes] = []
        normalized_docs: list[NormalizedDocument] = []
        all_text_blocks: list[PdfTextBlock] = []
        pending_fingerprints: list[tuple[str, list[PageFingerprint]]] = []

        if extracted_data:
            findings.extend(
                analyze_cross_field(
                    extracted_data,
                    document_type=policy.document_type,
                    policy=policy,
                    document_context=standalone_context or None,
                )
            )

        for idx, (file_name, raw, mime_type) in enumerate(files):
            if not raw:
                raise ValidationError(f"{file_name} is empty.")
            if len(raw) > settings.max_upload_bytes:
                raise ValidationError(f"{file_name} exceeds maximum upload size.")
            sha = hashlib.sha256(raw).hexdigest()
            ref = ArtifactRef(
                artifact_id=new_id("src"),
                module="fraud",
                kind="source_document",
                storage_key=f"fraud/{analysis_id}/source-{idx}-{file_name}",
                sha256=sha,
                mime_type=mime_type,
                byte_size=len(raw),
            )

            doc, preview_refs = await self._normalize_and_persist_previews(analysis_id, ref, raw)
            normalized_docs.append(doc)
            generated.extend(preview_refs)
            all_text_blocks.extend(doc.pdf_text_blocks)

            f_t1, a_t1, fps = await self._run_stage1_for_doc(
                analysis_id=analysis_id,
                case_id=effective_case,
                account_id=account_id,
                doc=doc,
                policy=policy,
                evidence_bytes=evidence_bytes,
            )
            findings.extend(f_t1)
            generated.extend(a_t1)
            if fps:
                pending_fingerprints.append((doc.sha256, fps))

            f_t3, a_t3 = await self._run_stage3_for_doc(
                analysis_id=analysis_id,
                doc=doc,
                policy=policy,
                evidence_bytes=evidence_bytes,
            )
            findings.extend(f_t3)
            generated.extend(a_t3)

        findings, has_colocation = corroborate_and_elevate(findings, all_text_blocks)
        score, severity, short_circuit, four_eyes, breakdown = score_findings(
            findings,
            policy=policy,
            has_colocation=has_colocation,
        )
        if standalone_context:
            breakdown = breakdown.model_copy(update={"document_context": standalone_context})
        explanation = await self._maybe_explain(findings, normalized_docs, evidence_bytes)

        return await self._store.save_analysis(
            analysis_id=analysis_id,
            case_id=effective_case,
            account_id=account_id,
            mode="standalone",
            risk_score=score,
            severity=severity,
            short_circuit_recommended=short_circuit,
            requires_four_eyes=four_eyes,
            findings=findings,
            generated_artifacts=generated,
            source_filenames=[file_name for file_name, _raw, _mime in files],
            explanation=explanation,
            score_breakdown=breakdown,
            fingerprint_batches=pending_fingerprints,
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
