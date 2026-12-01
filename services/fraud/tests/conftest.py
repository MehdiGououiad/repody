"""Shared synthetic forensic fixtures and in-memory test doubles for ``repody_fraud``."""

import io
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pikepdf
import pytest
from httpx import AsyncClient, Response
from PIL import Image, ImageDraw

from repody_common.contracts import ArtifactRef, FraudFinding, FraudSeverity
from repody_common.ids import new_id
from repody_fraud.app.service import FraudService
from repody_fraud.detectors.fingerprint import hamming_distance
from repody_fraud.schemas.analyses import (
    SEVERITY_KEYS,
    AnalysisMode,
    AnalysisResponse,
    FingerprintMatch,
    FraudAnalysisListResponse,
    FraudAnalysisSummary,
    PageFingerprint,
)
from repody_fraud.schemas.jobs import ScanJobResponse
from repody_fraud.schemas.policy import (
    FraudPolicy,
    ScoreBreakdown,
    get_default_policy,
    resolve_document_type,
)


class InlineFraudJobs:
    """Run the analysis in-process so HTTP contract tests can read the completed report."""

    def __init__(self, service: FraudService) -> None:
        self._service = service

    async def submit(self, *, idempotency_key: str | None, **kwargs: Any) -> ScanJobResponse:
        report = await self._service.run_standalone_analysis(**kwargs)
        return ScanJobResponse(
            id=new_id("fjob"),
            status="completed",
            analysis_id=report.id,
            error=None,
            created_at=report.created_at,
        )


async def read_submitted_report(client: AsyncClient, accepted: Response) -> dict[str, Any]:
    assert accepted.status_code == 202, accepted.text
    job = ScanJobResponse.model_validate(accepted.json())
    assert accepted.url.join(accepted.headers["Location"]).path == f"/v1/analyses/jobs/{job.id}"
    assert job.status == "completed"
    response = await client.get(f"/v1/analyses/{job.analysis_id}")
    assert response.status_code == 200, response.text
    return response.json()


class InMemoryArtifactStorage:
    """In-memory ``ArtifactStorage`` test double."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = (data, content_type)

    async def get_bytes(
        self, key: str, *, bucket: str | None = None, max_bytes: int | None = None
    ) -> bytes:
        data = self.objects[key][0]
        if max_bytes is not None and len(data) > max_bytes:
            raise ValueError("Artifact exceeds the read limit.")
        return data


class InMemoryFraudStore:
    """In-memory ``FraudStore`` test double with perceptual Hamming search and policy lookup."""

    def __init__(self) -> None:
        self.analyses: dict[str, AnalysisResponse] = {}
        self.fingerprints: list[dict[str, Any]] = []
        self.policies: dict[tuple[str | None, str], FraudPolicy] = {}

    async def ping(self) -> bool:
        return True

    async def get_policy(
        self,
        *,
        account_id: str | None,
        document_type: str,
    ) -> FraudPolicy:
        resolved = resolve_document_type(document_type)
        if (account_id, resolved) in self.policies:
            return self.policies[(account_id, resolved)].model_copy(deep=True)
        if (None, resolved) in self.policies:
            return self.policies[(None, resolved)].model_copy(deep=True)
        return get_default_policy(resolved)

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
        resp = AnalysisResponse(
            id=analysis_id,
            case_id=case_id,
            account_id=account_id,
            mode=mode,
            risk_score=risk_score,
            severity=severity,
            short_circuit_recommended=short_circuit_recommended,
            requires_four_eyes=requires_four_eyes,
            findings=list(findings),
            generated_artifacts=list(generated_artifacts),
            source_filenames=list(source_filenames or []),
            explanation=explanation,
            document_type=(
                resolve_document_type(score_breakdown.document_type)
                if score_breakdown
                else "generic"
            ),
            policy_version=score_breakdown.policy_version if score_breakdown else None,
            decision_band=score_breakdown.decision_band if score_breakdown else None,
            score_breakdown=score_breakdown,
            created_at=datetime.now(UTC),
        )
        self.analyses[analysis_id] = resp
        for sha256, fingerprints in fingerprint_batches or []:
            await self._add_fingerprints(
                analysis_id=analysis_id,
                case_id=case_id,
                account_id=account_id,
                sha256=sha256,
                fingerprints=fingerprints,
            )
        return resp

    async def get_analysis(
        self,
        analysis_id: str,
        *,
        account: str | None,
    ) -> AnalysisResponse | None:
        record = self.analyses.get(analysis_id)
        if record is None or (account is not None and record.account_id != account):
            return None
        return record

    async def list_analyses(
        self,
        *,
        account: str | None,
        severity: FraudSeverity | None = None,
        q: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> FraudAnalysisListResponse:
        q_lower = q.lower() if q else None
        faceted: list[AnalysisResponse] = []
        for record in self.analyses.values():
            if account is not None and record.account_id != account:
                continue
            if q_lower is not None:
                matches_id = q_lower in record.id.lower()
                matches_case = record.case_id is not None and q_lower in record.case_id.lower()
                matches_file = any(q_lower in name.lower() for name in record.source_filenames)
                if not (matches_id or matches_case or matches_file):
                    continue
            faceted.append(record)

        counts_by_severity: dict[FraudSeverity, int] = dict.fromkeys(SEVERITY_KEYS, 0)
        requires_four_eyes_count = 0
        for record in faceted:
            counts_by_severity[record.severity] += 1
            if record.requires_four_eyes:
                requires_four_eyes_count += 1

        filtered = [r for r in faceted if severity is None or r.severity == severity]
        filtered.sort(key=lambda r: (r.created_at, r.id), reverse=True)
        page = filtered[offset : offset + limit]

        return FraudAnalysisListResponse(
            items=[
                FraudAnalysisSummary(
                    id=r.id,
                    case_id=r.case_id,
                    mode=r.mode,
                    created_at=r.created_at,
                    source_filenames=list(r.source_filenames),
                    risk_score=r.risk_score,
                    severity=r.severity,
                    findings_count=len(r.findings),
                    short_circuit_recommended=r.short_circuit_recommended,
                    requires_four_eyes=r.requires_four_eyes,
                    artifact_count=len(r.generated_artifacts),
                    document_type=r.document_type,
                    policy_version=r.policy_version,
                    decision_band=r.decision_band,
                    score_breakdown=r.score_breakdown,
                )
                for r in page
            ],
            total=len(filtered),
            counts_by_severity=counts_by_severity,
            requires_four_eyes_count=requires_four_eyes_count,
        )

    async def _add_fingerprints(
        self,
        *,
        analysis_id: str,
        case_id: str | None,
        account_id: str | None,
        sha256: str,
        fingerprints: list[PageFingerprint],
    ) -> None:
        for fp in fingerprints:
            self.fingerprints.append(
                {
                    "id": new_id("fp"),
                    "analysis_id": analysis_id,
                    "case_id": case_id,
                    "account_id": account_id,
                    "page": fp.page,
                    "sha256": sha256,
                    "phash_bits": fp.phash_bits,
                    "dhash_bits": fp.dhash_bits,
                    "pdq_bits": fp.pdq_bits,
                    "object_graph_hash": fp.object_graph_hash,
                }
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
        matches: list[FingerprintMatch] = []
        for entry in self.fingerprints:
            if account is not None and entry["account_id"] != account:
                continue
            if exclude_case_id is not None and entry["case_id"] == exclude_case_id:
                continue
            dist = hamming_distance(entry["phash_bits"], phash_bits)
            graph_match = bool(
                object_graph_hash and entry.get("object_graph_hash") == object_graph_hash
            )
            pdq_dist: int | None = None
            prior_pdq = entry.get("pdq_bits")
            if pdq_bits and prior_pdq and len(pdq_bits) == len(prior_pdq):
                pdq_dist = hamming_distance(prior_pdq, pdq_bits)
            if dist <= max_distance or (pdq_dist is not None and pdq_dist <= 31):
                matches.append(
                    FingerprintMatch(
                        fingerprint_id=entry["id"],
                        prior_analysis_id=entry["analysis_id"],
                        prior_case_id=entry["case_id"],
                        page=entry["page"],
                        hamming_distance=dist,
                        prior_sha256=entry.get("sha256"),
                        pdq_hamming_distance=pdq_dist,
                        object_graph_match=graph_match,
                    )
                )
        matches.sort(key=lambda m: m.hamming_distance)
        return matches[:5]


def _page_pdf_bytes(
    image: Image.Image,
    *,
    info_producer: str,
    xmp_producer: str | None = None,
) -> bytes:
    """Create a clean PDF page wrapping a rendered bitmap image via ``pikepdf``."""
    pdf = pikepdf.Pdf.new()
    width, height = image.size
    page = pdf.add_blank_page(page_size=(width, height))
    raw_rgb = image.convert("RGB").tobytes()
    img_stream = pikepdf.Stream(
        pdf,
        raw_rgb,
        Type=pikepdf.Name("/XObject"),
        Subtype=pikepdf.Name("/Image"),
        Width=width,
        Height=height,
        ColorSpace=pikepdf.Name("/DeviceRGB"),
        BitsPerComponent=8,
    )
    page.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im0=img_stream))
    page.Contents = pikepdf.Stream(
        pdf,
        f"q {width} 0 0 {height} 0 0 cm /Im0 Do Q".encode("ascii"),
    )
    pdf.docinfo["/Producer"] = info_producer
    with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
        meta["pdf:Producer"] = xmp_producer or info_producer
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()


def make_clean_pdf(label: str = "INVOICE #2026-001 TOTAL 120.00") -> bytes:
    """Build a valid single-revision PDF with consistent metadata."""
    img = Image.new("RGB", (600, 300), color=(248, 250, 252))
    draw = ImageDraw.Draw(img)
    draw.rectangle([(24, 24), (576, 276)], outline=(30, 41, 59), width=3)
    draw.text((48, 80), label, fill=(15, 23, 42))
    return _page_pdf_bytes(img, info_producer="RepodyERP 2.0")


def make_tampered_incremental_pdf() -> bytes:
    """Build a real ISO 32000 incremental PDF revision altering visual pixels & /Producer."""
    from pyhanko.pdf_utils import generic
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter

    img_rev1 = Image.new("RGB", (600, 300), color=(255, 255, 255))
    d1 = ImageDraw.Draw(img_rev1)
    d1.rectangle([(20, 20), (580, 280)], outline=(0, 0, 0), width=4)
    d1.rectangle([(80, 100), (260, 180)], fill=(30, 64, 175))

    rev1_bytes = _page_pdf_bytes(img_rev1, info_producer="OfficialBilling 1.0")
    buf = io.BytesIO(rev1_bytes)
    writer = IncrementalPdfFileWriter(buf, strict=False)
    overlay_ref = writer.add_object(
        generic.StreamObject(stream_data=b"q 0.9 0.1 0.1 rg 320 60 220 140 re f Q")
    )
    writer.add_stream_to_page(0, overlay_ref)
    writer.set_info(
        generic.DictionaryObject(
            {generic.NameObject("/Producer"): generic.TextStringObject("Adobe Photoshop 25.0")}
        )
    )
    writer.write_in_place()
    return buf.getvalue()


def make_js_pdf() -> bytes:
    """Build a PDF containing an embedded ``/OpenAction`` JavaScript dictionary."""
    base = make_clean_pdf("JS CHECK")
    pdf = pikepdf.open(io.BytesIO(base))
    pdf.Root["/OpenAction"] = pikepdf.Dictionary(
        S=pikepdf.Name("/JavaScript"),
        JS="app.alert('test');",
    )
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()


def make_clean_jpeg() -> bytes:
    """Create a smooth uniform JPEG image."""
    rng = np.random.default_rng(7)
    arr = np.full((320, 480, 3), 210, dtype=np.int16)
    noise = rng.integers(-6, 7, size=(320, 480, 3), dtype=np.int16)
    arr = np.clip(arr + noise, 0, 255).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def make_tampered_copy_move_png() -> bytes:
    """Create an image with a high-detail textured patch cloned (copy-move) cleanly."""
    rng = np.random.default_rng(42)
    arr = np.full((400, 600, 3), 235, dtype=np.uint8)
    patch = rng.integers(0, 255, size=(120, 120, 3), dtype=np.uint8)
    # Paint the exact textured patch in two distinct locations >= 25px apart.
    arr[40:160, 40:160] = patch
    arr[220:340, 400:520] = patch
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def fraud_store() -> InMemoryFraudStore:
    return InMemoryFraudStore()


@pytest.fixture
def fraud_storage() -> InMemoryArtifactStorage:
    return InMemoryArtifactStorage()


@pytest.fixture
def fraud_service(
    fraud_store: InMemoryFraudStore,
    fraud_storage: InMemoryArtifactStorage,
) -> FraudService:
    return FraudService(store=fraud_store, storage=fraud_storage)
