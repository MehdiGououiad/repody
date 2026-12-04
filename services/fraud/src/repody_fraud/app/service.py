"""Fraud Shield use cases: inspect a case's source files and decide whether a person should look.

Each file first passes intake (its type by its first bytes, encryption, JavaScript or attached
files, page and pixel limits), then three file checks run on each PDF (signatures, edit history,
metadata). An image gets a page preview but no checks, so it is marked as not fully inspected and
goes to review. All the parsing of one file runs in a child process with memory and CPU limits
(``app/sandbox.py``): a file that crashes the parsers or exceeds a limit goes to review, and the
task carries on. Business checks
on the extracted data (totals, dates, cross-document consistency) are IDP workflow rules.

Fraud keeps no state (ADR 015): Core stores every result. A scan is deterministic, so its analysis
id is derived from the files it read and the check version: scanning the same files again, in a
retry or in a later stage of the same pipeline, gives the same id, the same findings and the same
preview keys, and Core reviews one analysis once.
"""

from __future__ import annotations

import asyncio
import hashlib
from functools import partial
from typing import Any

from PIL import Image

from repody_common.contracts import (
    ArtifactRef,
    FraudFinding,
    FraudPostVerifyInput,
    FraudPostVerifyOutput,
    FraudPreCheckInput,
    FraudPreCheckOutput,
    FraudScanInput,
    FraudScanOutput,
)
from repody_fraud.app.ports import ArtifactStorage
from repody_fraud.app.sandbox import SandboxFailure, SandboxLimits, run_isolated
from repody_fraud.app.scoring import INCOMPLETE_COVERAGE, NOT_INSPECTED, score_findings
from repody_fraud.detectors.document import Document, load_document
from repody_fraud.detectors.intake import (
    FILE_LIMIT_EXCEEDED,
    FILE_UNREADABLE,
    MAX_IMAGE_PIXELS,
    check_intake,
    file_finding,
)
from repody_fraud.detectors.pdf_metadata import analyze_pdf_metadata
from repody_fraud.detectors.pdf_revisions import analyze_pdf_revisions
from repody_fraud.detectors.pdf_signatures import analyze_pdf_signatures
from repody_fraud.schemas.analyses import GeneratedEvidence, evidence_storage_prefix
from repody_fraud.schemas.errors import ValidationError
from repody_fraud.schemas.policy import POLICY_VERSION, resolve_document_type
from repody_fraud.settings import get_settings


def analysis_id_for(account_id: str | None, sources: list[ArtifactRef]) -> str:
    """The same files, account and check version always give the same analysis id."""
    files = sorted(f"{ref.artifact_id}:{ref.sha256.lower()}" for ref in sources)
    key = "\n".join([POLICY_VERSION, account_id or "", *files])
    return "frd_" + hashlib.sha256(key.encode()).hexdigest()[:40]


def _coverage_finding(doc: Document, detail: str) -> FraudFinding:
    return FraudFinding(
        detector="scan_coverage",
        tier=1,
        code=INCOMPLETE_COVERAGE,
        severity="low",
        signal_class="contextual",
        signal_family="scan_coverage",
        title="Not fully inspected",
        detail=f"{doc.artifact.storage_key.rsplit('/', 1)[-1]}: {detail}",
        source_artifact_id=doc.artifact.artifact_id,
        evidence_data={"total_pages": doc.page_count},
    )


def inspect_document(
    doc: Document, *, max_pages: int, trust_store: str | None
) -> list[FraudFinding]:
    """The file checks for one document that passed intake."""
    if not doc.is_pdf:
        return [_coverage_finding(doc, "images get no file checks yet; a person should look.")]
    findings = [
        *analyze_pdf_signatures(
            doc.raw_bytes, trust_store_pem_path=trust_store, revision_ends=doc.revision_ends
        ),
        *analyze_pdf_revisions(doc.raw_bytes, doc.revision_ends, max_pages=max_pages),
        *analyze_pdf_metadata(doc.raw_bytes),
    ]
    if doc.page_count > max_pages:
        findings.append(
            _coverage_finding(
                doc, f"the edit history was compared on {max_pages} of {doc.page_count} pages."
            )
        )
    return [f.model_copy(update={"source_artifact_id": doc.artifact.artifact_id}) for f in findings]


def inspect_file(
    artifact: ArtifactRef, data: bytes, *, max_pages: int, trust_store: str | None
) -> dict[str, list[dict[str, Any]]]:
    """Intake, previews and checks of one file, as plain data: the sandboxed child's work."""
    # Pillow's own decompression-bomb guard, at the intake's pixel cap (it raises at twice this).
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    intake = check_intake(data)
    findings = list(intake.findings)
    previews: list[GeneratedEvidence] = []
    if not intake.blocked:
        try:
            doc = load_document(artifact, data, max_pages=max_pages)
        except ValueError as exc:
            findings.append(
                file_finding(
                    FILE_UNREADABLE, "The file can't be read", f"{exc} A person should look."
                )
            )
        else:
            previews = doc.previews
            findings.extend(inspect_document(doc, max_pages=max_pages, trust_store=trust_store))
    return {
        "findings": [
            f.model_copy(update={"source_artifact_id": artifact.artifact_id}).model_dump()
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
    """Runs the file checks on a case's sources and returns the result to Core."""

    def __init__(
        self, storage: ArtifactStorage, *, trust_store_pem_path: str | None = None
    ) -> None:
        settings = get_settings()
        self._storage = storage
        self._trust_store = trust_store_pem_path or settings.trust_store_pem_path
        self._limits = SandboxLimits(
            memory_mb=settings.sandbox_memory_mb, cpu_seconds=settings.sandbox_cpu_seconds
        )

    async def _inspect(
        self, ref: ArtifactRef, raw: bytes, *, max_pages: int
    ) -> tuple[list[FraudFinding], list[GeneratedEvidence]]:
        """One file's findings and previews, from a child process a hostile file can't escape."""
        work = partial(inspect_file, ref, raw, max_pages=max_pages, trust_store=self._trust_store)
        result = await asyncio.to_thread(run_isolated, work, limits=self._limits)
        if isinstance(result, SandboxFailure):
            return [_failure_finding(ref, result)], []
        return (
            [FraudFinding.model_validate(item) for item in result["findings"]],
            [GeneratedEvidence.model_validate(item) for item in result["previews"]],
        )

    async def _store_preview(
        self, analysis_id: str, item: GeneratedEvidence, source: ArtifactRef, page: int
    ) -> ArtifactRef:
        # The key is derived from the analysis and the page: a repeated scan overwrites it.
        key = f"{evidence_storage_prefix(analysis_id)}{source.artifact_id}-{item.file_name}"
        await self._storage.put_bytes(key, item.data, item.mime_type)
        return ArtifactRef(
            artifact_id="art-" + hashlib.sha256(key.encode()).hexdigest()[:32],
            module="fraud",
            kind=item.kind,
            storage_key=key,
            bucket=get_settings().s3_bucket,
            sha256=hashlib.sha256(item.data).hexdigest(),
            mime_type=item.mime_type,
            byte_size=len(item.data),
            source_artifact_id=source.artifact_id,
            page=page,
        )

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

    async def scan(
        self, *, account_id: str | None, artifacts: list[ArtifactRef], document_type: str | None
    ) -> dict[str, Any]:
        """Download, check and score a case's sources: the fields every Fraud output shares."""
        settings = get_settings()
        blobs = await self._download_verified(artifacts)
        if not blobs:
            raise ValidationError("A fraud scan needs a source document.")
        analysis_id = analysis_id_for(account_id, [ref for ref, _ in blobs])
        findings: list[FraudFinding] = []
        previews: list[ArtifactRef] = []
        for ref, raw in blobs:
            file_findings, file_previews = await self._inspect(
                ref, raw, max_pages=settings.max_pages
            )
            for page, item in enumerate(file_previews, start=1):
                previews.append(await self._store_preview(analysis_id, item, ref, page))
            findings.extend(file_findings)
        doc_type = resolve_document_type(document_type)
        score, severity, requires_review, breakdown = score_findings(
            findings, document_type=doc_type
        )
        return {
            "analysis_id": analysis_id,
            "risk_score": score,
            "severity": severity,
            "short_circuit_recommended": False,
            "requires_four_eyes": requires_review,
            "incomplete_page_coverage": any(f.code in NOT_INSPECTED for f in findings),
            "document_type": doc_type,
            "policy_version": breakdown.policy_version,
            "decision_band": breakdown.decision_band,
            "score_breakdown": breakdown.model_dump(mode="json"),
            "source_filenames": [ref.storage_key.rsplit("/", 1)[-1] for ref, _ in blobs],
            "findings": findings,
            "generated_artifacts": previews,
        }

    async def run_pre_check(self, payload: FraudPreCheckInput) -> FraudPreCheckOutput:
        """Inspect the sources before extraction. It never rejects: Fraud only flags."""
        result = await self.scan(
            account_id=payload.case.account_id,
            artifacts=payload.artifacts or payload.case.artifacts,
            document_type=payload.document_type,
        )
        return FraudPreCheckOutput.model_validate(result)

    async def run_post_verify(self, payload: FraudPostVerifyInput) -> FraudPostVerifyOutput:
        """The same file checks after extraction. On the same files it returns the pre-check's
        analysis id, so Core doesn't review the document twice."""
        result = await self.scan(
            account_id=payload.case.account_id,
            artifacts=payload.artifacts or payload.case.artifacts,
            document_type=payload.document_type,
        )
        return FraudPostVerifyOutput.model_validate(result)

    async def run_scan(self, payload: FraudScanInput) -> FraudScanOutput:
        """A standalone scan, started by Core for the Fraud-only product."""
        result = await self.scan(
            account_id=payload.case.account_id,
            artifacts=payload.artifacts or payload.case.artifacts,
            document_type=payload.document_type,
        )
        return FraudScanOutput.model_validate(result)
