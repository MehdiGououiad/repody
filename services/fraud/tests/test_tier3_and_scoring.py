"""Unit tests for lean Tier-3 visual forensics, corroboration, and calibrated banking scoring."""

from __future__ import annotations

import hashlib
import io

import pikepdf
import pytest
from PIL import Image, ImageDraw
from tests.conftest import make_clean_pdf, make_tampered_copy_move_png

from repody_common.contracts import ArtifactRef, FraudFinding
from repody_fraud.app.corroboration import (
    bbox_containment,
    bbox_iou,
    corroborate_and_elevate,
)
from repody_fraud.app.scoring import compute_risk_score, score_findings
from repody_fraud.detectors.ingest import PdfTextBlock, normalize_document
from repody_fraud.detectors.visual_classical import (
    analyze_visual_classical,
    analyze_visual_classical_bytes,
)
from repody_fraud.schemas.policy import get_default_policy


def _make_ref(data: bytes, mime_type: str, key: str = "fraud/test/doc") -> ArtifactRef:
    return ArtifactRef(
        artifact_id="art-t3-1",
        module="fraud",
        kind="source_document",
        storage_key=key,
        sha256=hashlib.sha256(data).hexdigest(),
        mime_type=mime_type,
        byte_size=len(data),
    )


def _make_vector_invoice_pdf() -> bytes:
    """Create a crisp white-background vector PDF with text, table rules, and barcode-like bars."""
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(595, 842))
    page.Resources = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(
            F1=pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name.Helvetica,
            )
        )
    )
    stream = (
        b"0 0 0 rg 0 0 0 RG 1 w\n"
        b"50 700 495 1 re f\n"
        b"50 660 495 1 re f\n"
        b"50 620 495 1 re f\n"
        b"50 580 495 1 re f\n"
        b"420 740 2 40 re f 425 740 3 40 re f 431 740 1 40 re f 435 740 4 40 re f\n"
        b"BT /F1 14 Tf 60 760 Td (ACME BANKING INVOICE #2026-8841) Tj ET\n"
        b"BT /F1 11 Tf 60 675 Td (Item A   Qty 2   Unit 500.00   Total 1000.00 EUR) Tj ET\n"
        b"BT /F1 11 Tf 60 635 Td (Item B   Qty 1   Unit 200.00   Total  200.00 EUR) Tj ET\n"
        b"BT /F1 12 Tf 60 595 Td (TOTAL AMOUNT DUE: 1200.00 EUR) Tj ET\n"
    )
    page.Contents = pdf.make_stream(stream)
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()


def _make_table_grid_png() -> bytes:
    """Create a clean white image with repeated horizontal/vertical table borders and checkboxes."""
    img = Image.new("RGB", (600, 420), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    for y in range(40, 380, 40):
        draw.line([(30, y), (570, y)], fill=(20, 20, 20), width=2)
    for x in (30, 180, 340, 570):
        draw.line([(x, 40), (x, 360)], fill=(20, 20, 20), width=2)
    for row in range(6):
        y = 50 + row * 40
        draw.rectangle([(45, y), (65, y + 20)], outline=(0, 0, 0), width=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 1. Tier-3 Classical Visual Forensics (Native JPEG ELA + ZNCC Copy-Move)
# ---------------------------------------------------------------------------


def test_clean_vector_pdf_and_table_grid_produce_zero_false_positives() -> None:
    pdf_bytes = _make_vector_invoice_pdf()
    doc = normalize_document(_make_ref(pdf_bytes, "application/pdf"), pdf_bytes)
    res = analyze_visual_classical(doc)
    assert res.findings == []

    score, severity, short_circuit, four_eyes, breakdown = score_findings(
        res.findings,
        policy=get_default_policy("invoice"),
    )
    assert score == 0
    assert severity == "clean"
    assert short_circuit is False
    assert four_eyes is False
    assert breakdown.decision_band == "auto_pass"

    clean_pdf_bytes = make_clean_pdf()
    clean_doc = normalize_document(_make_ref(clean_pdf_bytes, "application/pdf"), clean_pdf_bytes)
    assert analyze_visual_classical(clean_doc).findings == []

    grid_png = _make_table_grid_png()
    grid_doc = normalize_document(_make_ref(grid_png, "image/png"), grid_png)
    assert analyze_visual_classical(grid_doc).findings == []


def test_classical_sift_akaze_copy_move_and_backward_compat_wrappers() -> None:
    clone_png = make_tampered_copy_move_png()
    ref = _make_ref(clone_png, "image/png")
    doc = normalize_document(ref, clone_png)

    res = analyze_visual_classical(doc)
    clone_findings = [f for f in res.findings if f.code == "VISUAL_COPY_MOVE_CLONE"]
    assert len(clone_findings) == 1
    finding = clone_findings[0]
    assert finding.signal_class == "corroborating"
    assert finding.signal_family == "visual_classical"
    assert finding.bbox is not None
    assert finding.evidence_data is not None
    assert finding.evidence_data["mean_zncc"] >= 0.85
    assert len(res.evidence) == 1
    assert res.evidence[0][1].data.startswith(b"\x89PNG")

    compat_a = analyze_visual_classical_bytes(ref, clone_png)
    compat_b = analyze_visual_classical(clone_png, "image/png")
    assert any(f.code == "VISUAL_COPY_MOVE_CLONE" for f in compat_a.findings)
    assert any(f.code == "VISUAL_COPY_MOVE_CLONE" for f in compat_b.findings)


# ---------------------------------------------------------------------------
# 2. Spatial Corroboration & Calibrated Two-Tier Banking Scoring
# ---------------------------------------------------------------------------


def test_corroborate_and_elevate_maps_text_blocks_and_detects_cross_family_colocation() -> None:
    assert bbox_iou((0.0, 0.0, 0.5, 0.5), (0.0, 0.0, 0.5, 0.5)) == pytest.approx(1.0)
    assert bbox_containment((0.1, 0.1, 0.9, 0.9), (0.2, 0.2, 0.3, 0.3)) == pytest.approx(1.0)

    text_blocks = [
        PdfTextBlock(
            text="Total Amount",
            bbox=(0.10, 0.50, 0.30, 0.54),
            page=1,
            font_name="ABCDEF+Helvetica",
            font_size=12.0,
        ),
        PdfTextBlock(
            text="$9,000.00",
            bbox=(0.40, 0.50, 0.52, 0.54),
            page=1,
            font_name="XYZABC+Helvetica",
            font_size=12.0,
        ),
    ]
    visual_finding = FraudFinding(
        detector="visual_classical",
        tier=3,
        code="VISUAL_ELA_ANOMALY",
        severity="medium",
        title="Hotspot over numeric amount",
        detail="Localized ELA hotspot.",
        page=1,
        bbox=(0.38, 0.49, 0.54, 0.55),
        signal_class="corroborating",
        signal_family="visual_classical",
        confidence=0.62,
    )
    font_finding = FraudFinding(
        detector="pdf_fonts",
        tier=1,
        code="FONT_BINARY_STRUCTURE_ANOMALY",
        severity="medium",
        title="Embedded font binary anomaly",
        detail="Embedded font binary modified after creation.",
        page=1,
        bbox=(0.40, 0.50, 0.52, 0.54),
        signal_class="corroborating",
        signal_family="pdf_fonts",
        confidence=0.62,
    )

    elevated, has_colocation = corroborate_and_elevate([visual_finding, font_finding], text_blocks)
    assert has_colocation is True
    assert elevated[0].field_path == "total_amount"
    assert elevated[1].field_path == "total_amount"
    assert elevated[0].evidence_data is not None
    assert "pdf_fonts" in elevated[0].evidence_data["colocated_families"]

    score_no_co, _, sc_no_co, _, bd_no_co = score_findings(elevated, has_colocation=False)
    score_co, sev_co, sc_co, fe_co, bd_co = score_findings(elevated, has_colocation=True)
    assert score_co > score_no_co
    assert bd_co.colocation_boost == 15.0
    assert bd_no_co.colocation_boost == 0.0
    assert score_co <= 79
    assert sev_co == "high"
    assert sc_no_co is False
    assert sc_co is False
    assert fe_co is True
    assert bd_co.decision_band == "four_eyes_review"


def test_scoring_canva_invoice_auto_pass_and_contextual_amplification() -> None:
    canva_finding = FraudFinding(
        detector="pdf_structure",
        tier=1,
        code="PDF_SUSPICIOUS_PRODUCER",
        severity="high",
        title="Authoring tool noted",
        detail="Authoring metadata references canva (Producer='Canva').",
        signal_class="corroborating",
        signal_family="pdf_structure",
        confidence=0.70,
    )
    invoice_policy = get_default_policy("invoice")
    score, severity, short_circuit, four_eyes, breakdown = score_findings(
        [canva_finding],
        policy=invoice_policy,
    )
    assert score <= invoice_policy.contextual_standalone_cap
    assert severity in ("clean", "low")
    assert short_circuit is False
    assert four_eyes is False
    assert breakdown.decision_band == "auto_pass"

    corroborating = FraudFinding(
        detector="visual_classical",
        tier=3,
        code="VISUAL_ELA_ANOMALY",
        severity="medium",
        title="ELA anomaly",
        detail="Localized JPEG compression divergence.",
        signal_class="corroborating",
        signal_family="visual_classical",
        confidence=0.65,
    )
    base_score, _, _, _, _ = score_findings([corroborating], policy=invoice_policy)
    amp_score, _, _, _, amp_bd = score_findings(
        [corroborating, canva_finding],
        policy=invoice_policy,
    )
    assert amp_score > base_score
    assert amp_bd.contextual_modifier > 0.0


def test_scoring_10_page_noisy_scan_capped_at_single_family_cap() -> None:
    noisy_scan_findings = [
        FraudFinding(
            detector="visual_classical",
            tier=3,
            code="VISUAL_ELA_ANOMALY",
            severity="high",
            title=f"Page {page} ELA anomaly",
            detail="Compression drift.",
            page=page,
            signal_class="corroborating",
            signal_family="visual_classical",
            confidence=0.92,
        )
        for page in range(1, 11)
    ]
    policy = get_default_policy("bank_statement")
    score, severity, short_circuit, four_eyes, breakdown = score_findings(
        noisy_scan_findings,
        policy=policy,
    )
    assert score <= policy.single_family_cap
    assert breakdown.single_family_cap_applied is True
    assert short_circuit is False
    assert four_eyes is True
    assert severity == "high"
    assert breakdown.decision_band == "four_eyes_review"


def test_scoring_hard_signal_triggers_short_circuit_and_soft_only_caps_at_79() -> None:
    soft_findings = [
        FraudFinding(
            detector="d",
            tier=3,
            code=f"SOFT_{idx}",
            severity="high",
            title="Soft signal",
            detail="Statistical signal.",
            signal_class="corroborating",
            signal_family=family,
            confidence=0.90,
        )
        for idx, family in enumerate(
            ("visual_classical", "pdf_fonts", "pdf_xobjects", "pdf_structure")
        )
    ]
    soft_score, soft_sev, soft_sc, soft_fe, soft_bd = score_findings(
        soft_findings,
        policy=get_default_policy("generic"),
        has_colocation=True,
    )
    assert soft_score == 79
    assert soft_sev == "high"
    assert soft_sc is False
    assert soft_fe is True
    assert soft_bd.soft_short_circuit_cap_applied is True
    assert soft_bd.decision_band == "four_eyes_review"

    hard_finding = FraudFinding(
        detector="pdf_signatures",
        tier=1,
        code="PDF_SIG_SHADOW_ATTACK",
        severity="critical",
        title="PDF Shadow Attack detected",
        detail="Unsigned trailing bytes alter rendered content.",
        signal_class="hard",
        signal_family="pdf_signatures",
        confidence=0.98,
    )
    hard_score, hard_sev, hard_sc, hard_fe, hard_bd = score_findings(
        [hard_finding],
        policy=get_default_policy("bank_statement"),
    )
    assert hard_score >= 85
    assert hard_sev == "critical"
    assert hard_sc is True
    assert hard_fe is True
    assert hard_bd.hard_floor_applied is True
    assert hard_bd.hard_signal_codes == ["PDF_SIG_SHADOW_ATTACK"]
    assert hard_bd.decision_band == "short_circuit_reject"

    w_score, w_sev, w_sc, w_fe = compute_risk_score([hard_finding])
    assert (w_score, w_sev, w_sc, w_fe) == (hard_score, hard_sev, hard_sc, hard_fe)
