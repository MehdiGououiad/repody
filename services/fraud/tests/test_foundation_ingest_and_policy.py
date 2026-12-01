"""Unit tests for Stage 0 normalization, swappable ports, and document-type policy schemas."""

import hashlib
import io
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime

import pikepdf
import pytest
from PIL import Image
from tests.conftest import make_clean_jpeg, make_tampered_incremental_pdf

from repody_common.contracts import ArtifactRef, FraudFinding
from repody_fraud.app.ports import GenAiDetector, VisualExplainer, VisualTamperingDetector
from repody_fraud.detectors.ingest import (
    NormalizedDocument,
    extract_pdf_revision_ends,
    normalize_document,
)
from repody_fraud.detectors.render import render_pdf_pages
from repody_fraud.schemas.analyses import AnalysisResponse, DetectorResult, FraudAnalysisSummary
from repody_fraud.schemas.policy import (
    DEFAULT_POLICIES,
    ScoreBreakdown,
    get_default_policy,
    resolve_document_type,
)


def _make_artifact(data: bytes, mime_type: str, key: str = "fraud/test/doc") -> ArtifactRef:
    return ArtifactRef(
        artifact_id="art-test-1",
        module="fraud",
        kind="source_document",
        storage_key=key,
        sha256=hashlib.sha256(data).hexdigest(),
        mime_type=mime_type,
        byte_size=len(data),
    )


def _make_rich_text_and_jpeg_pdf() -> bytes:
    """Build a single-revision PDF with visible/invisible text, JPEG XObject, and %%EOF in a stream."""
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(595, 842))

    jpeg_bytes = make_clean_jpeg()
    with Image.open(io.BytesIO(jpeg_bytes)) as jpeg_img:
        jw, jh = jpeg_img.size

    jpeg_stream = pikepdf.Stream(
        pdf,
        jpeg_bytes,
        Type=pikepdf.Name.XObject,
        Subtype=pikepdf.Name.Image,
        Width=jw,
        Height=jh,
        ColorSpace=pikepdf.Name.DeviceRGB,
        BitsPerComponent=8,
        Filter=pikepdf.Name.DCTDecode,
    )
    # Add an unrelated uncompressed stream containing a decoy %%EOF marker.
    decoy_stream = pikepdf.Stream(pdf, b"prefix\n%%EOF\nsuffix")
    page["/RepodyDecoy"] = decoy_stream

    page.Resources = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(
            F1=pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name.Helvetica,
            )
        ),
        XObject=pikepdf.Dictionary(Im0=jpeg_stream),
    )
    page.Contents = pdf.make_stream(
        b"q 240 0 0 160 50 400 cm /Im0 Do Q\n"
        b"BT /F1 12 Tf 72 720 Td 0 Tr (TOTAL 1234.56 EUR) Tj "
        b"0 -24 Td 3 Tr (INVISIBLE_PROMPT) Tj ET\n"
    )
    buf = io.BytesIO()
    pdf.save(buf, compress_streams=False)
    return buf.getvalue()


def test_pdf_revision_offsets_ignore_eof_inside_streams() -> None:
    single = _make_rich_text_and_jpeg_pdf()
    # Confirm raw bytes actually contain more than one %%EOF token (one inside decoy stream).
    assert single.count(b"%%EOF") >= 2
    revs = extract_pdf_revision_ends(single)
    assert len(revs) == 1

    incremental = make_tampered_incremental_pdf()
    inc_revs = extract_pdf_revision_ends(incremental)
    assert len(inc_revs) == 2
    assert inc_revs[0] < inc_revs[1]


def test_pdf_render_budget_preserves_multiple_pages() -> None:
    buffer = io.BytesIO()
    with pikepdf.Pdf.new() as pdf:
        for _ in range(3):
            pdf.add_blank_page(page_size=(600, 1200))
        pdf.save(buffer)
    total, rasters = render_pdf_pages(
        buffer.getvalue(), max_pages=3, dpi=150, max_pixels_per_page=20_000, max_total_pixels=40_000
    )
    assert total == len(rasters) == 3
    counts = [page.shape[0] * page.shape[1] for page in rasters]
    assert max(counts) <= 20_000
    assert sum(counts) <= 40_000


def test_normalize_document_pdf_single_pass_extracts_all_layers() -> None:
    pdf_bytes = _make_rich_text_and_jpeg_pdf()
    art = _make_artifact(pdf_bytes, "application/pdf", "fraud/test/statement.pdf")
    doc = normalize_document(art, pdf_bytes, max_pages=5, dpi=150)

    assert doc.is_pdf is True
    assert doc.sha256 == art.sha256
    assert doc.page_count == 1
    assert len(doc.pages_rgb) == 1
    assert doc.pages_rgb[0].ndim == 3
    assert doc.pages_rgb[0].shape[2] == 3
    assert len(doc.page_previews) == 1
    assert doc.page_previews[0].kind == "page_preview"
    assert doc.page_previews[0].data.startswith(b"\x89PNG")
    assert len(doc.pdf_revision_ends) == 1

    # Text blocks include both visible and Tr=3 invisible text with normalized bboxes.
    visible = [b for b in doc.pdf_text_blocks if "TOTAL" in b.text]
    invisible = [b for b in doc.pdf_text_blocks if "INVISIBLE_PROMPT" in b.text]
    assert visible
    assert visible[0].render_mode == 0
    assert invisible
    assert invisible[0].render_mode == 3
    for block in doc.pdf_text_blocks:
        x1, y1, x2, y2 = block.bbox
        assert 0.0 <= x1 <= x2 <= 1.0
        assert 0.0 <= y1 <= y2 <= 1.0
        assert block.page == 1

    # Embedded JPEG XObject preserves raw bytes, quantization tables, bbox, and effective DPI.
    assert len(doc.embedded_images) == 1
    emb = doc.embedded_images[0]
    assert emb.mime_type == "image/jpeg"
    assert emb.width == 480
    assert emb.height == 320
    assert emb.quantization_tables is not None
    assert 0 in emb.quantization_tables
    assert emb.bbox is not None
    assert emb.effective_dpi is not None
    assert emb.effective_dpi > 100.0

    # Font inventory captures Helvetica usage.
    helvetica = [f for f in doc.font_inventory if "Helvetica" in f.font_name]
    assert helvetica
    assert helvetica[0].char_count > 0
    assert helvetica[0].embedded is False

    with pytest.raises(FrozenInstanceError):
        doc.sha256 = "mutated"  # type: ignore[misc]


def test_normalize_document_raster_image_and_pixel_guard() -> None:
    jpeg_bytes = make_clean_jpeg()
    art = _make_artifact(jpeg_bytes, "image/jpeg", "fraud/test/photo.jpg")
    doc = normalize_document(art, jpeg_bytes, max_pixels_per_page=10_000)

    assert doc.is_pdf is False
    assert doc.page_count == 1
    assert len(doc.pages_rgb) == 1
    h, w, _ = doc.pages_rgb[0].shape
    assert h * w <= 10_000
    assert len(doc.page_previews) == 1
    assert doc.page_previews[0].kind == "page_preview"
    assert len(doc.embedded_images) == 1
    assert doc.embedded_images[0].quantization_tables is not None

    with pytest.raises(ValueError, match="empty"):
        normalize_document(art, b"")


def test_policy_defaults_and_analysis_schema_extensions() -> None:
    assert set(DEFAULT_POLICIES.keys()) == {
        "invoice",
        "bank_statement",
        "payslip",
        "identity_doc",
        "generic",
    }
    assert resolve_document_type("Bank-Statement") == "bank_statement"
    assert resolve_document_type("unknown_doc") == "generic"
    assert resolve_document_type(None) == "generic"

    bank_policy = get_default_policy("bank_statement")
    assert bank_policy.enable_benford_check is True
    assert bank_policy.require_hard_signal_for_short_circuit is True
    invoice_policy = get_default_policy("invoice")
    assert "canva" in invoice_policy.allowed_producers
    # Mutating returned copy must not affect DEFAULT_POLICIES.
    invoice_policy.allowed_producers.append("custom-erp")
    assert "custom-erp" not in DEFAULT_POLICIES["invoice"].allowed_producers

    breakdown = ScoreBreakdown(
        document_type="bank_statement",
        decision_band="four_eyes_review",
        corroborating_family_scores={"font_forensics": 42.0},
        noisy_or_score=42.0,
        final_score=42,
    )
    now = datetime.now(UTC)
    resp = AnalysisResponse(
        id="frd-1",
        case_id="case-1",
        account_id="acc-1",
        mode="standalone",
        risk_score=42,
        severity="medium",
        short_circuit_recommended=False,
        requires_four_eyes=True,
        document_type="bank_statement",
        policy_version=bank_policy.policy_version,
        decision_band="four_eyes_review",
        score_breakdown=breakdown,
        created_at=now,
    )
    assert AnalysisResponse.model_validate_json(resp.model_dump_json()) == resp

    summary = FraudAnalysisSummary(
        id="frd-1",
        mode="standalone",
        created_at=now,
        risk_score=0,
        severity="clean",
        findings_count=0,
        short_circuit_recommended=False,
        requires_four_eyes=False,
        artifact_count=1,
    )
    assert summary.document_type == "generic"
    assert summary.decision_band is None


def test_swappable_ports_structural_typing() -> None:
    class StubTamperDetector:
        name = "catnet_v2"

        def is_available(self) -> bool:
            return True

        def analyze_document_sync(
            self,
            document: NormalizedDocument,
            *,
            max_pages: int = 5,
        ) -> DetectorResult:
            return DetectorResult()

    class StubGenAiDetector:
        name = "commfor_384"

        def is_available(self) -> bool:
            return True

        def analyze_document_sync(
            self,
            document: NormalizedDocument,
            *,
            max_pages: int = 5,
        ) -> DetectorResult:
            return DetectorResult()

    class StubExplainer:
        async def explain_region(
            self,
            image_png: bytes,
            findings: list[FraudFinding],
            *,
            reference_crop_png: bytes | None = None,
        ) -> str | None:
            return "note"

    tamper: VisualTamperingDetector = StubTamperDetector()
    genai: GenAiDetector = StubGenAiDetector()
    explainer: VisualExplainer = StubExplainer()
    assert tamper.is_available()
    assert genai.is_available()
    assert explainer is not None


def test_fraud_settings_requires_oidc_in_production_and_staging() -> None:
    from pydantic import ValidationError

    from repody_fraud.settings import FraudSettings

    for env in ("production", "staging"):
        with pytest.raises(ValidationError, match="FRAUD_OIDC_ENABLED"):
            FraudSettings(deployment_environment=env, oidc_enabled=False)

        with pytest.raises(ValidationError, match="FRAUD_OIDC_ISSUER"):
            FraudSettings(
                deployment_environment=env,
                oidc_enabled=True,
                oidc_issuer=None,
                oidc_audience="repody-api",
            )

        with pytest.raises(ValidationError, match="FRAUD_OIDC_AUDIENCE"):
            FraudSettings(
                deployment_environment=env,
                oidc_enabled=True,
                oidc_issuer="https://auth.example.com/realms/repody",
                oidc_audience=None,
            )

        valid = FraudSettings(
            deployment_environment=env,
            oidc_enabled=True,
            oidc_issuer="https://auth.example.com/realms/repody",
            oidc_audience="repody-api",
        )
        assert valid.oidc_enabled is True
