"""Fraud Shield use cases: stateless forensic inspection of one source file (``fraud.inspect_file.v1``).

Each file first passes intake (its type by its first bytes, encryption, JavaScript or attached
files, page and pixel limits), then deterministic file checks run:
- PDFs: signatures (pyHanko + AcroForm), edit history (PDFium), visual whiteout/hidden text
  (PDFium), fonts embedded twice on a page (PDFium), and metadata (DocInfo, bounded XMP,
  trailer ID).
- Images: Pillow EXIF/PNG/XMP metadata checks plus a coverage notice so a human reviews pixel
  authenticity.

All parsing of one file runs in an isolated Linux child process with address-space, RSS, CPU,
wall-clock, and IPC caps (``app/sandbox.py``): a hostile file goes to review and never crashes the
worker. Fraud keeps no state (ADR 002): Core owns cases, multi-file aggregation, and decisions.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
from collections.abc import Callable
from contextlib import nullcontext
from functools import partial

import pikepdf
import structlog
from PIL import Image

from repody_common.contracts import (
    MAX_CASE_FILES,
    MAX_FRAUD_EVIDENCE_BYTES,
    MAX_TASK_PAYLOAD_BYTES,
    ArtifactRef,
    FraudEvidence,
    FraudEvidenceRef,
    FraudFinding,
    FraudInspectFileInput,
    FraudInspectFileOutput,
)
from repody_fraud.app.ports import ArtifactStorage
from repody_fraud.app.sandbox import SandboxFailure, SandboxLimits, inspect_isolated
from repody_fraud.app.scoring import INCOMPLETE_COVERAGE, NOT_INSPECTED, score_findings
from repody_fraud.detectors.barcodes import analyze_image_barcodes, analyze_pdf_barcodes
from repody_fraud.detectors.c2pa_check import analyze_c2pa
from repody_fraud.detectors.document import Document, PageLimitExceededError, load_document
from repody_fraud.detectors.image_metadata import analyze_image_metadata
from repody_fraud.detectors.intake import (
    FILE_LIMIT_EXCEEDED,
    FILE_UNREADABLE,
    MAX_IMAGE_PIXELS,
    check_intake,
    file_finding,
    file_type,
)
from repody_fraud.detectors.mrz import analyze_pdf_mrz
from repody_fraud.detectors.pdf_fonts import analyze_pdf_fonts
from repody_fraud.detectors.pdf_metadata import analyze_pdf_metadata
from repody_fraud.detectors.pdf_revisions import analyze_pdf_revisions
from repody_fraud.detectors.pdf_signatures import analyze_pdf_signatures
from repody_fraud.detectors.pdf_visual import analyze_pdf_visual
from repody_fraud.detectors.pdf_xml import analyze_pdf_xml
from repody_fraud.schemas.analyses import FileInspection, GeneratedEvidence
from repody_fraud.schemas.errors import ValidationError
from repody_fraud.schemas.policy import POLICY_VERSION, resolve_document_type
from repody_fraud.settings import get_settings

log = structlog.get_logger(__name__)

# The stage includes preview metadata twice and needs room for routing and case metadata.
_INLINE_REPORT_BYTES = MAX_TASK_PAYLOAD_BYTES // (3 * MAX_CASE_FILES)


def preview_storage_prefix(account_id: str | None, file_sha256: str) -> str:
    """Tenant-scoped, content-addressed S3 prefix so repeated inspections are idempotent."""
    scope = hashlib.sha256((account_id or "__default__").encode()).hexdigest()[:16]
    return f"fraud/{POLICY_VERSION}/{scope}/{file_sha256[:16]}/"


def _coverage_finding(doc: Document, detail: str) -> FraudFinding:
    return FraudFinding(
        detector="scan_coverage",
        code=INCOMPLETE_COVERAGE,
        severity="low",
        signal_class="contextual",
        signal_family="scan_coverage",
        title="Not fully inspected",
        detail=f"{doc.artifact.storage_key.rsplit('/', 1)[-1]}: {detail}",
        source_artifact_id=doc.artifact.artifact_id,
        evidence_data={"total_pages": doc.page_count},
    )


def _run_detector_safely(
    name: str,
    doc: Document,
    fn: Callable[[], list[FraudFinding]],
) -> list[FraudFinding]:
    """Isolate one detector so an unexpected parser crash never erases earlier findings."""
    try:
        return fn()
    except Exception as exc:  # one detector's crash must not erase the others
        log.warning("fraud_detector_failed", detector=name, exc_info=exc)
        return [
            _coverage_finding(
                doc,
                f"the {name} check failed unexpectedly ({type(exc).__name__}); review required.",
            )
        ]


def _inspect_document(
    doc: Document,
    *,
    max_pages: int,
    trust_store: str | None,
    pdf: pikepdf.Pdf | None = None,
) -> list[FraudFinding]:
    """The file checks for one document that passed intake."""
    if not doc.is_pdf:
        return [
            *_run_detector_safely(
                "image_metadata", doc, lambda: analyze_image_metadata(doc.raw_bytes)
            ),
            *_run_detector_safely(
                "image_barcodes", doc, lambda: analyze_image_barcodes(doc.raw_bytes)
            ),
            *_run_detector_safely("c2pa", doc, lambda: analyze_c2pa(doc.raw_bytes)),
            _coverage_finding(
                doc, "images have metadata checks only; a person should review pixel authenticity."
            ),
        ]

    findings = [
        *_run_detector_safely(
            "pdf_signatures",
            doc,
            lambda: analyze_pdf_signatures(
                doc.raw_bytes, trust_store_pem_path=trust_store, pdf=pdf
            ),
        ),
        *_run_detector_safely(
            "pdf_revisions",
            doc,
            lambda: analyze_pdf_revisions(doc.raw_bytes, doc.revision_ends, max_pages=max_pages),
        ),
        *_run_detector_safely(
            "pdf_visual", doc, lambda: analyze_pdf_visual(doc.raw_bytes, max_pages=max_pages)
        ),
        *_run_detector_safely(
            "pdf_xml", doc, lambda: analyze_pdf_xml(doc.raw_bytes, max_pages=max_pages, pdf=pdf)
        ),
        *_run_detector_safely(
            "pdf_barcodes", doc, lambda: analyze_pdf_barcodes(doc.raw_bytes, max_pages=max_pages)
        ),
        *_run_detector_safely(
            "pdf_mrz", doc, lambda: analyze_pdf_mrz(doc.raw_bytes, max_pages=max_pages)
        ),
        *_run_detector_safely("c2pa", doc, lambda: analyze_c2pa(doc.raw_bytes)),
        *_run_detector_safely(
            "pdf_fonts", doc, lambda: analyze_pdf_fonts(doc.raw_bytes, max_pages=max_pages)
        ),
        *_run_detector_safely(
            "pdf_metadata", doc, lambda: analyze_pdf_metadata(doc.raw_bytes, pdf=pdf)
        ),
    ]
    if doc.page_count > max_pages:
        findings.append(
            _coverage_finding(
                doc, f"the edit history was compared on {max_pages} of {doc.page_count} pages."
            )
        )
    return findings


def _open_pdf(data: bytes) -> pikepdf.Pdf | None:
    """pikepdf's view of a PDF, shared by intake, signatures and metadata.

    ``None`` for an image, or a PDF pikepdf can't open: intake then reports why (a password) or
    leaves the page renderer to decide whether it can be read.
    """
    if file_type(data) != "pdf":
        return None
    try:
        return pikepdf.open(io.BytesIO(data))
    except (pikepdf.PasswordError, pikepdf.PdfError):
        return None


def inspect_file(
    artifact: ArtifactRef, data: bytes, *, max_pages: int, trust_store: str | None
) -> dict[str, object]:
    """Intake, previews and checks of one file, as plain data: the sandboxed child's work."""
    # Pillow's own decompression-bomb guard, at the intake's pixel cap (it raises at twice this).
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    pdf = _open_pdf(data)
    page_count = 0
    previews: list[GeneratedEvidence] = []
    with pdf if pdf is not None else nullcontext():
        intake = check_intake(data, pdf=pdf)
        findings = list(intake.findings)
        if not intake.blocked:
            try:
                doc = load_document(
                    artifact,
                    data,
                    max_pages=max_pages,
                    is_linearized=intake.is_linearized if pdf is not None else None,
                )
            except PageLimitExceededError as exc:
                findings.append(
                    file_finding(
                        FILE_LIMIT_EXCEEDED,
                        "Too many pages to inspect",
                        str(exc),
                        evidence={"total_pages": exc.total_pages, "max_pages": exc.max_pages},
                    )
                )
            except ValueError as exc:
                findings.append(
                    file_finding(
                        FILE_UNREADABLE, "The file can't be read", f"{exc} A person should look."
                    )
                )
            else:
                page_count = doc.page_count
                previews = doc.previews
                findings.extend(
                    _inspect_document(doc, max_pages=max_pages, trust_store=trust_store, pdf=pdf)
                )
    return {
        "page_count": page_count,
        "findings": [
            f.model_copy(update={"source_artifact_id": artifact.artifact_id}).model_dump(
                mode="json"
            )
            for f in findings
        ],
        "previews": [item.model_dump() for item in previews],
    }


def _failure_finding(artifact: ArtifactRef, failure: SandboxFailure) -> FraudFinding:
    if failure.reason == "limit":
        finding = file_finding(
            FILE_LIMIT_EXCEEDED,
            "Too costly to inspect",
            "Reading the file went over the memory or time limit, so it was not inspected.",
            evidence={"limit": failure.detail},
        )
    else:
        finding = file_finding(
            FILE_UNREADABLE,
            "The file can't be read",
            "The file stopped the reader, so it was not inspected. A person should look.",
            evidence={"error": failure.detail},
        )
    return finding.model_copy(update={"source_artifact_id": artifact.artifact_id})


class FraudService:
    """Stateless single-file Fraud Shield inspection service."""

    def __init__(self, storage: ArtifactStorage) -> None:
        settings = get_settings()
        self._storage = storage
        self._trust_store = settings.trust_store_pem_path
        self._limits = SandboxLimits(
            memory_mb=settings.sandbox_memory_mb,
            rss_mb=settings.sandbox_rss_mb,
            cpu_seconds=settings.sandbox_cpu_seconds,
            ipc_max_bytes=settings.sandbox_ipc_max_mb * 1024 * 1024,
        )

    async def _inspect(self, ref: ArtifactRef, raw: bytes, *, max_pages: int) -> FileInspection:
        """One file's page count, findings and previews from an isolated child process."""
        work = partial(inspect_file, ref, raw, max_pages=max_pages, trust_store=self._trust_store)
        result = await inspect_isolated(work, limits=self._limits)
        if isinstance(result, SandboxFailure):
            return FileInspection(page_count=0, findings=[_failure_finding(ref, result)])
        return FileInspection.model_validate(result)  # the child's answer is untrusted data

    async def _store_preview(
        self,
        prefix: str,
        item: GeneratedEvidence,
        source: ArtifactRef,
        page: int,
    ) -> ArtifactRef:
        digest = hashlib.sha256(item.data).hexdigest()
        key = f"{prefix}{source.artifact_id}/{digest}/{item.file_name}"
        await self._storage.put_bytes(key, item.data, item.mime_type)
        return ArtifactRef(
            artifact_id="art-" + hashlib.sha256(key.encode()).hexdigest()[:32],
            module="fraud",
            kind=item.kind,
            storage_key=key,
            bucket=get_settings().s3_bucket,
            sha256=digest,
            mime_type=item.mime_type,
            byte_size=len(item.data),
            source_artifact_id=source.artifact_id,
            page=page,
        )

    async def _download_verified(self, ref: ArtifactRef) -> bytes:
        limit = get_settings().max_upload_bytes
        if ref.kind != "source_document":
            raise ValidationError("Fraud inspection requires a source document.")
        if ref.byte_size > limit:
            raise ValidationError("Source document exceeds the maximum upload size limit.")
        try:
            raw = await self._storage.get_bytes(ref.storage_key, bucket=ref.bucket, max_bytes=limit)
        except ValueError as exc:
            raise ValidationError(
                "Source document is outside the permitted storage limits."
            ) from exc
        if hashlib.sha256(raw).hexdigest().lower() != ref.sha256.lower():
            raise ValidationError(f"Artifact {ref.artifact_id} SHA-256 mismatch.")
        return raw

    async def inspect(self, payload: FraudInspectFileInput) -> FraudInspectFileOutput:
        """Download, verify, inspect, and score one source document."""
        settings = get_settings()
        ref = payload.source
        raw = await self._download_verified(ref)
        inspection = await self._inspect(ref, raw, max_pages=settings.max_pages)
        findings = inspection.findings
        prefix = preview_storage_prefix(payload.account_id, ref.sha256.lower())
        previews = list(
            await asyncio.gather(
                *(
                    self._store_preview(prefix, item, ref, page)
                    for page, item in enumerate(inspection.previews, start=1)
                )
            )
        )
        doc_type = resolve_document_type(payload.document_type)
        score, severity, review_codes = score_findings(findings)
        result = FraudInspectFileOutput(
            source_artifact_id=ref.artifact_id,
            file_sha256=ref.sha256.lower(),
            policy_version=POLICY_VERSION,
            document_type=doc_type,
            page_count=inspection.page_count,
            incomplete_page_coverage=any(f.code in NOT_INSPECTED for f in findings),
            requires_review=bool(review_codes),
            review_codes=review_codes,
            risk_score=score,
            severity=severity,
            findings=findings,
            previews=previews,
        )
        return await self._handoff(payload, result)

    async def _handoff(
        self, payload: FraudInspectFileInput, result: FraudInspectFileOutput
    ) -> FraudInspectFileOutput:
        # Older callers need inline data.
        if (
            payload.accept_evidence_ref
            and len(result.model_dump_json().encode()) > _INLINE_REPORT_BYTES
        ):
            data = (
                FraudEvidence(findings=result.findings, previews=result.previews)
                .model_dump_json()
                .encode()
            )
            if len(data) > MAX_FRAUD_EVIDENCE_BYTES:
                raise ValidationError("Fraud evidence exceeds the per-document storage limit.")
            ref = FraudEvidenceRef(
                bucket=get_settings().s3_bucket, sha256=hashlib.sha256(data).hexdigest()
            )
            await self._storage.put_bytes(
                ref.storage_key(payload.account_id), data, "application/json"
            )
            result = result.model_copy(update={"findings": [], "previews": [], "evidence_ref": ref})
        if len(result.model_dump_json().encode()) > MAX_TASK_PAYLOAD_BYTES:
            raise ValidationError("Fraud inspection exceeds the task payload limit.")
        return result
