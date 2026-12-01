"""Comprehensive Tier-1 PDF, font, XObject, text-mismatch, signature, revision, C2PA, and PDQ tests."""

from __future__ import annotations

import hashlib
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pikepdf
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from PIL import Image, ImageDraw
from pyhanko.pdf_utils import generic
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.sign import signers

from repody_common.contracts import ArtifactRef
from repody_fraud.detectors.c2pa_provenance import (
    analyze_c2pa_provenance,
    evaluate_c2pa_manifest,
)
from repody_fraud.detectors.fingerprint import (
    compute_document_fingerprints,
    compute_page_hashes,
    compute_pdq_bits,
    compute_pdq_dihedral_bits,
    compute_visual_embedding_onnx,
    hamming_distance_bits,
    min_pdq_dihedral_distance,
)
from repody_fraud.detectors.ingest import EmbeddedImageInfo, normalize_document
from repody_fraud.detectors.pdf_fonts import analyze_pdf_fonts
from repody_fraud.detectors.pdf_revision_diff import analyze_pdf_revision_diff
from repody_fraud.detectors.pdf_signatures import analyze_pdf_signatures
from repody_fraud.detectors.pdf_structure import (
    analyze_pdf_structure,
    compute_pdf_object_graph_hash,
)
from repody_fraud.detectors.pdf_text_mismatch import analyze_pdf_text_mismatch
from repody_fraud.detectors.pdf_xobjects import analyze_pdf_xobjects


def _make_artifact(data: bytes, mime_type: str = "application/pdf") -> ArtifactRef:
    return ArtifactRef(
        artifact_id="art-t1-test",
        module="fraud",
        kind="source_document",
        storage_key="fraud/test/doc.pdf",
        sha256=hashlib.sha256(data).hexdigest(),
        mime_type=mime_type,
        byte_size=len(data),
    )


def _make_minimal_ttf_bytes(
    *, created: int = 3_700_000_000, modified: int = 3_700_000_100
) -> bytes:
    """Build a tiny valid TrueType font binary via ``fontTools.fontBuilder``."""
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "A"])
    fb.setupCharacterMap({65: "A"})
    pen = TTGlyphPen(None)
    pen.moveTo((100, 0))
    pen.lineTo((100, 700))
    pen.lineTo((500, 700))
    pen.lineTo((500, 0))
    pen.closePath()
    glyph_a = pen.glyph()
    empty_pen = TTGlyphPen(None)
    fb.setupGlyf({".notdef": empty_pen.glyph(), "A": glyph_a})
    fb.setupHorizontalMetrics({".notdef": (500, 0), "A": (600, 100)})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "TestFont", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    fb.setupHead(unitsPerEm=1000, created=created, modified=modified)
    buf = io.BytesIO()
    fb.save(buf)
    return buf.getvalue()


def _make_subset_font_dict(
    pdf: pikepdf.Pdf,
    base_font: str,
    *,
    embed_ttf: bool = True,
) -> pikepdf.Dictionary:
    """Create a spec-compliant ISO 32000 subsetted TrueType font dictionary for ``pdfplumber``."""
    descriptor = pikepdf.Dictionary(
        Type=pikepdf.Name.FontDescriptor,
        FontName=pikepdf.Name(f"/{base_font.lstrip('/')}"),
        Flags=32,
        FontBBox=pikepdf.Array([0, -200, 1000, 800]),
        ItalicAngle=0,
        Ascent=800,
        Descent=-200,
        CapHeight=700,
        StemV=80,
    )
    if embed_ttf:
        descriptor["/FontFile2"] = pdf.make_stream(_make_minimal_ttf_bytes())
    return pikepdf.Dictionary(
        Type=pikepdf.Name.Font,
        Subtype=pikepdf.Name.TrueType,
        BaseFont=pikepdf.Name(f"/{base_font.lstrip('/')}"),
        FirstChar=32,
        LastChar=122,
        Widths=pikepdf.Array([550] * (122 - 32 + 1)),
        FontDescriptor=descriptor,
    )


def _make_text_pdf(
    content_stream: bytes,
    *,
    fonts: dict[str, pikepdf.Dictionary] | None = None,
    xobjects: dict[str, pikepdf.Stream] | None = None,
    producer: str = "RepodyERP 2.0",
    page_size: tuple[int, int] = (595, 842),
) -> bytes:
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=page_size)
    font_dict = fonts or {
        "F1": pikepdf.Dictionary(
            Type=pikepdf.Name.Font,
            Subtype=pikepdf.Name.Type1,
            BaseFont=pikepdf.Name.Helvetica,
        )
    }
    res_kwargs: dict[str, Any] = {
        "Font": pikepdf.Dictionary({f"/{k.lstrip('/')}": v for k, v in font_dict.items()})
    }
    if xobjects:
        res_kwargs["XObject"] = pikepdf.Dictionary(
            {f"/{k.lstrip('/')}": v for k, v in xobjects.items()}
        )
    page.Resources = pikepdf.Dictionary(**res_kwargs)
    page.Contents = pdf.make_stream(content_stream)
    pdf.docinfo["/Producer"] = producer
    with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
        meta["pdf:Producer"] = producer
    out = io.BytesIO()
    pdf.save(out, compress_streams=False)
    return out.getvalue()


def _make_jpeg_bytes(
    width: int,
    height: int,
    *,
    quality: int = 92,
    seed: int = 1,
    icc_profile: bytes | None = None,
    xmp_packet: bytes | None = None,
) -> bytes:
    rng = np.random.default_rng(seed)
    arr = rng.integers(30, 225, size=(height, width, 3), dtype=np.uint8)
    img = Image.fromarray(arr)
    buf = io.BytesIO()
    save_kwargs: dict[str, Any] = {"format": "JPEG", "quality": quality}
    if icc_profile is not None:
        save_kwargs["icc_profile"] = icc_profile
    img.save(buf, **save_kwargs)
    raw = buf.getvalue()
    if xmp_packet is not None:
        # Inject an APP1 XMP segment right after JPEG SOI (0xFFD8).
        payload = b"http://ns.adobe.com/xap/1.0/\x00" + xmp_packet
        seg_len = len(payload) + 2
        app1 = b"\xff\xe1" + seg_len.to_bytes(2, "big") + payload
        raw = raw[:2] + app1 + raw[2:]
    return raw


def _make_self_signed_cert_and_key(tmp_path: Path) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "FR"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Repody Test Bank CA"),
            x509.NameAttribute(NameOID.COMMON_NAME, "Repody Test Signer"),
        ]
    )
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=True,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "signer.pem"
    key_path = tmp_path / "signer.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


# ---------------------------------------------------------------------------
# 1. pdf_structure.py tests
# ---------------------------------------------------------------------------


def test_pdf_structure_detects_timestamp_paradox_xmp_history_and_trailer_id_drift() -> None:
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(595, 842))
    pdf.docinfo["/Producer"] = "RepodyERP 2.0"
    pdf.docinfo["/CreationDate"] = "D:20260510120000Z"
    pdf.docinfo["/ModDate"] = "D:20260509120000Z"  # ModDate < CreationDate!

    xmp_xml = b"""<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>
    <x:xmpmeta xmlns:x="adobe:ns:meta/">
      <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
               xmlns:pdf="http://ns.adobe.com/pdf/1.3/"
               xmlns:xmp="http://ns.adobe.com/xap/1.0/"
               xmlns:xmpMM="http://ns.adobe.com/xap/1.0/mm/"
               xmlns:stEvt="http://ns.adobe.com/xap/1.0/sType/ResourceEvent#">
        <rdf:Description rdf:about="">
          <pdf:Producer>RepodyERP 2.0</pdf:Producer>
          <xmp:CreateDate>2026-05-01T10:00:00Z</xmp:CreateDate>
          <xmp:ModifyDate>2026-05-10T10:00:00Z</xmp:ModifyDate>
          <xmpMM:History>
            <rdf:Seq>
              <rdf:li stEvt:action="created" stEvt:softwareAgent="RepodyERP 2.0" stEvt:when="2026-05-01T10:00:00Z"/>
              <rdf:li stEvt:action="saved" stEvt:softwareAgent="Adobe Photoshop 25.0" stEvt:when="2026-05-10T10:00:00Z"/>
            </rdf:Seq>
          </xmpMM:History>
        </rdf:Description>
      </rdf:RDF>
    </x:xmpmeta>
    <?xpacket end="w"?>"""
    pdf.Root["/Metadata"] = pikepdf.Stream(
        pdf,
        xmp_xml,
        Type=pikepdf.Name.Metadata,
        Subtype=pikepdf.Name.XML,
    )
    out = io.BytesIO()
    pdf.save(out, static_id=False)
    raw = out.getvalue()

    findings = analyze_pdf_structure(raw)
    by_code = {f.code: f for f in findings}
    assert "PDF_TIMESTAMP_PARADOX" in by_code
    assert by_code["PDF_TIMESTAMP_PARADOX"].signal_class == "corroborating"
    assert "PDF_METADATA_MISMATCH" in by_code
    assert "PDF_XMP_HISTORY_EDITED" in by_code
    assert by_code["PDF_XMP_HISTORY_EDITED"].evidence_data is not None

    # Now append an incremental revision that changes /Trailer /ID[1] != /ID[0].
    buf = io.BytesIO(raw)
    writer = IncrementalPdfFileWriter(buf, strict=False)
    writer.write_in_place()
    edited_bytes = buf.getvalue()
    inc_by_code = {f.code: f for f in analyze_pdf_structure(edited_bytes)}
    assert "PDF_TRAILER_ID_MISMATCH" in inc_by_code
    trailer_finding = inc_by_code["PDF_TRAILER_ID_MISMATCH"]
    assert trailer_finding.signal_class == "contextual"
    assert trailer_finding.severity == "low"


def test_pdf_structure_producer_matrix_contextual_vs_corroborating() -> None:
    canva_pdf = _make_text_pdf(b"BT /F1 12 Tf 72 720 Td (INVOICE 100.00) Tj ET", producer="Canva")
    inv_findings = analyze_pdf_structure(canva_pdf, document_type="invoice")
    assert len(inv_findings) == 1
    assert inv_findings[0].code == "PDF_SUSPICIOUS_PRODUCER"
    assert inv_findings[0].signal_class == "contextual"
    assert inv_findings[0].confidence < 0.5

    bank_findings = analyze_pdf_structure(canva_pdf, document_type="bank_statement")
    assert bank_findings[0].signal_class == "corroborating"

    ps_pdf = _make_text_pdf(
        b"BT /F1 12 Tf 72 720 Td (INVOICE 100.00) Tj ET",
        producer="Adobe Photoshop 25.0",
    )
    ps_findings = analyze_pdf_structure(ps_pdf, document_type="invoice")
    assert ps_findings[0].code == "PDF_SUSPICIOUS_PRODUCER"
    assert ps_findings[0].signal_class == "corroborating"
    assert ps_findings[0].severity == "high"


def test_pdf_object_graph_hash_clusters_same_builder_and_separates_distinct_builders() -> None:
    # Two invoices from the same builder with different subset tags and different text values.
    pdf_a = _make_text_pdf(
        b"BT /F1 12 Tf 72 720 Td (TOTAL 120.00 EUR) Tj ET",
        fonts={
            "F1": pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name("/ABCDEF+ArialMT"),
            )
        },
    )
    pdf_b = _make_text_pdf(
        b"BT /F1 12 Tf 72 720 Td (TOTAL 9876.54 EUR) Tj ET",
        fonts={
            "F1": pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name("/XYZQWE+ArialMT"),
            )
        },
    )
    pdf_diff = _make_text_pdf(
        b"BT /F1 12 Tf 72 720 Td (TOTAL 120.00 EUR) Tj ET",
        fonts={
            "F1": pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name.Courier,
            )
        },
    )

    h_a = compute_pdf_object_graph_hash(pdf_a)
    h_b = compute_pdf_object_graph_hash(pdf_b)
    h_diff = compute_pdf_object_graph_hash(pdf_diff)
    assert h_a is not None
    assert len(h_a) == 64
    assert h_a == h_b
    assert h_a != h_diff
    assert compute_pdf_object_graph_hash(b"not-a-pdf") is None


# ---------------------------------------------------------------------------
# 2. pdf_fonts.py tests
# ---------------------------------------------------------------------------


def test_pdf_fonts_detects_subset_divergence_base14_injection_baseline_shift_and_invisible_text() -> (
    None
):
    # 1) Subset divergence on numeric line: ABCDEF+Arial vs XYZABC+Arial.
    pdf_sub = pikepdf.Pdf.new()
    p_sub = pdf_sub.add_blank_page(page_size=(595, 842))
    p_sub.Resources = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(
            F1=_make_subset_font_dict(pdf_sub, "ABCDEF+Arial"),
            F2=_make_subset_font_dict(pdf_sub, "XYZABC+Arial"),
        )
    )
    p_sub.Contents = pdf_sub.make_stream(
        b"BT /F1 12 Tf 72 720 Td (TOTAL 12) Tj /F2 12 Tf (99.00 EUR) Tj ET"
    )
    sub_buf = io.BytesIO()
    pdf_sub.save(sub_buf, compress_streams=False)

    subset_findings = analyze_pdf_fonts(sub_buf.getvalue())
    subset_hits = [f for f in subset_findings if f.code == "FONT_SUBSET_ANOMALY_ON_NUMERIC"]
    assert subset_hits
    assert subset_hits[0].signal_class == "corroborating"
    assert subset_hits[0].signal_family == "pdf_fonts"
    assert subset_hits[0].evidence_data is not None
    assert subset_hits[0].evidence_data["kind"] == "font_anomaly_table"
    assert len(subset_hits[0].evidence_data["rows"]) >= 2

    # 2) Base-14 injection inside an otherwise subsetted institutional PDF.
    pdf_b14 = pikepdf.Pdf.new()
    p_b14 = pdf_b14.add_blank_page(page_size=(595, 842))
    p_b14.Resources = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(
            F1=_make_subset_font_dict(pdf_b14, "ABCDEF+Inter-Regular"),
            F2=pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name.Helvetica,
            ),
        )
    )
    p_b14.Contents = pdf_b14.make_stream(
        b"BT /F1 12 Tf 72 720 Td (INSTITUTIONAL BANK STATEMENT BALANCE FOR MARCH 2026) Tj "
        b"/F2 12 Tf 0 -20 Td (9999.00) Tj ET"
    )
    b14_buf = io.BytesIO()
    pdf_b14.save(b14_buf, compress_streams=False)
    b14_codes = {f.code for f in analyze_pdf_fonts(b14_buf.getvalue())}
    assert "FONT_BASE14_INJECTION" in b14_codes

    # 3) Baseline Y-offset shift inside a numeric amount (digit shifted 2.5pt vertically).
    shifted_pdf = _make_text_pdf(
        b"BT /F1 12 Tf 72 720 Td (12) Tj 14 2.5 Td (9) Tj 7 -2.5 Td (5.00) Tj ET"
    )
    shift_codes = {f.code for f in analyze_pdf_fonts(shifted_pdf)}
    assert "FONT_BASELINE_KERNING_ANOMALY" in shift_codes

    # 4) Invisible text (Tr 3 + white-on-white).
    invis_pdf = _make_text_pdf(
        b"BT /F1 12 Tf 72 720 Td 0 Tr (VISIBLE 100.00) Tj "
        b"0 -20 Td 3 Tr (HIDDEN_PROMPT_999) Tj ET\n"
        b"q 1 1 1 rg BT /F1 12 Tf 72 660 Td 0 Tr (WHITE_HIDDEN) Tj ET Q\n"
    )
    invis_findings = [
        f for f in analyze_pdf_fonts(invis_pdf) if f.code == "PDF_INVISIBLE_TEXT_INJECTION"
    ]
    assert invis_findings
    assert invis_findings[0].signal_family == "pdf_fonts"


def test_pdf_fonts_fonttools_audits_corrupted_and_timestamp_paradox_fontfile2() -> None:
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(595, 842))
    bad_ttf = _make_minimal_ttf_bytes(created=3_750_000_000, modified=3_700_000_000)
    ff_stream = pdf.make_stream(bad_ttf)
    descriptor = pikepdf.Dictionary(
        Type=pikepdf.Name.FontDescriptor,
        FontName=pikepdf.Name("/ABCDEF+TestFont"),
        FontFile2=ff_stream,
    )
    page.Resources = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(
            F1=pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.TrueType,
                BaseFont=pikepdf.Name("/ABCDEF+TestFont"),
                FontDescriptor=descriptor,
            )
        )
    )
    page.Contents = pdf.make_stream(b"BT /F1 12 Tf 72 720 Td (A) Tj ET")
    buf = io.BytesIO()
    pdf.save(buf)

    findings = analyze_pdf_fonts(buf.getvalue())
    assert any(f.code == "FONT_BINARY_STRUCTURE_ANOMALY" for f in findings)


# ---------------------------------------------------------------------------
# 3. pdf_xobjects.py tests
# ---------------------------------------------------------------------------


def test_pdf_xobjects_detects_dpi_quant_icc_and_xmp_editor_anomalies() -> None:
    xmp_ps = (
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
        b'xmlns:xmp="http://ns.adobe.com/xap/1.0/">'
        b'<rdf:Description rdf:about="" xmp:CreatorTool="Adobe Photoshop 25.0" '
        b'xmp:CreateDate="2026-05-10T12:00:00Z" xmp:ModifyDate="2026-05-08T12:00:00Z"/>'
        b"</rdf:RDF></x:xmpmeta>"
    )
    # High-res 300 DPI JPEG (600x300 displayed at 144x72 pt -> 300 DPI), quality=95, ICC A
    jpeg_hi = _make_jpeg_bytes(600, 300, quality=95, seed=10, icc_profile=b"ICC_PROFILE_A" * 8)
    # Low-res 72 DPI JPEG (144x72 displayed at 144x72 pt -> 72 DPI), quality=45, ICC B + Photoshop XMP
    jpeg_lo = _make_jpeg_bytes(
        144,
        72,
        quality=45,
        seed=20,
        icc_profile=b"ICC_PROFILE_B" * 8,
        xmp_packet=xmp_ps,
    )

    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(595, 842))
    im0 = pikepdf.Stream(
        pdf,
        jpeg_hi,
        Type=pikepdf.Name.XObject,
        Subtype=pikepdf.Name.Image,
        Width=600,
        Height=300,
        ColorSpace=pikepdf.Name.DeviceRGB,
        BitsPerComponent=8,
        Filter=pikepdf.Name.DCTDecode,
    )
    im1 = pikepdf.Stream(
        pdf,
        jpeg_lo,
        Type=pikepdf.Name.XObject,
        Subtype=pikepdf.Name.Image,
        Width=144,
        Height=72,
        ColorSpace=pikepdf.Name.DeviceRGB,
        BitsPerComponent=8,
        Filter=pikepdf.Name.DCTDecode,
    )
    page.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im0=im0, Im1=im1))
    page.Contents = pdf.make_stream(
        b"q 144 0 0 72 50 500 cm /Im0 Do Q\nq 144 0 0 72 250 500 cm /Im1 Do Q\n"
    )
    out = io.BytesIO()
    pdf.save(out, compress_streams=False)
    pdf_bytes = out.getvalue()

    doc = normalize_document(_make_artifact(pdf_bytes), pdf_bytes)
    findings = analyze_pdf_xobjects(doc)
    codes = {f.code for f in findings}
    assert {
        "XOBJECT_DPI_MISMATCH",
        "XOBJECT_QUANT_MISMATCH",
        "XOBJECT_ICC_MISMATCH",
        "XOBJECT_EXIF_EDITOR_TRACE",
        "XOBJECT_TEMPORAL_PARADOX",
    }.issubset(codes)
    assert all(f.signal_family == "pdf_xobjects" for f in findings)

    # Raw-bytes fallback path produces the same core findings.
    raw_codes = {f.code for f in analyze_pdf_xobjects(pdf_bytes)}
    assert {"XOBJECT_DPI_MISMATCH", "XOBJECT_QUANT_MISMATCH"}.issubset(raw_codes)


# ---------------------------------------------------------------------------
# 4. pdf_text_mismatch.py tests
# ---------------------------------------------------------------------------


def test_pdf_text_mismatch_detects_whiteout_rect_raster_patch_and_ocr_contradiction() -> None:
    # 1) Whiteout rect drawn AFTER text -> HARD finding.
    whiteout_pdf = _make_text_pdf(
        b"BT /F1 12 Tf 72 720 Td (1250.00) Tj ET\nq 1 1 1 rg 68 712 65 20 re f Q\n"
    )
    findings = analyze_pdf_text_mismatch(whiteout_pdf, enable_ocr_diff=False)
    assert any(
        f.code == "PDF_WHITEOUT_MASK_OVER_TEXT" and f.signal_class == "hard" for f in findings
    )

    # Benign white background rect drawn BEFORE text -> ZERO false positives!
    benign_pdf = _make_text_pdf(
        b"q 1 1 1 rg 68 712 65 20 re f Q\nBT /F1 12 Tf 72 720 Td (1250.00) Tj ET\n"
    )
    assert analyze_pdf_text_mismatch(benign_pdf, enable_ocr_diff=False) == []

    # 2) Raster patch pasted directly over visible native text -> HARD finding.
    patch_jpeg = _make_jpeg_bytes(120, 40, quality=90, seed=5)
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(595, 842))
    patch_stream = pikepdf.Stream(
        pdf,
        patch_jpeg,
        Type=pikepdf.Name.XObject,
        Subtype=pikepdf.Name.Image,
        Width=120,
        Height=40,
        ColorSpace=pikepdf.Name.DeviceRGB,
        BitsPerComponent=8,
        Filter=pikepdf.Name.DCTDecode,
    )
    page.Resources = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(
            F1=pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name.Helvetica,
            )
        ),
        XObject=pikepdf.Dictionary(ImPatch=patch_stream),
    )
    page.Contents = pdf.make_stream(
        b"BT /F1 12 Tf 72 720 Td (1250.00) Tj ET\nq 80 0 0 24 68 712 cm /ImPatch Do Q\n"
    )
    buf = io.BytesIO()
    pdf.save(buf, compress_streams=False)
    raster_findings = analyze_pdf_text_mismatch(buf.getvalue(), enable_ocr_diff=False)
    assert any(
        f.code == "PDF_RASTER_PATCH_OVER_TEXT" and f.signal_class == "hard" for f in raster_findings
    )

    # 3) OCR vs PDF text-layer diff (deterministic OCR runner returning altered amount).
    def fake_ocr(
        _rgb: np.ndarray,
    ) -> list[tuple[str, float, tuple[float, float, float, float] | None]]:
        return [("9250.00", 0.98, (0.11, 0.12, 0.22, 0.16))]

    ocr_findings = analyze_pdf_text_mismatch(
        whiteout_pdf,
        enable_ocr_diff=True,
        ocr_runner=fake_ocr,
    )
    ocr_hits = [f for f in ocr_findings if f.code == "PDF_TEXT_OCR_WHITEOUT_MISMATCH"]
    assert ocr_hits
    assert ocr_hits[0].signal_class == "hard"
    assert ocr_hits[0].confidence == 0.96
    assert ocr_hits[0].evidence_data is not None
    assert ocr_hits[0].evidence_data["kind"] == "text_ocr_mismatch"


# ---------------------------------------------------------------------------
# 5. pdf_signatures.py tests (trust store, tamper, Shadow Attacks)
# ---------------------------------------------------------------------------


def test_pdf_signatures_trust_store_tamper_and_shadow_attacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cert_path, key_path = _make_self_signed_cert_and_key(tmp_path)
    base_pdf = _make_text_pdf(b"BT /F1 12 Tf 72 720 Td (SIGNED INVOICE 100.00) Tj ET")

    signer = signers.SimpleSigner.load(
        key_file=str(key_path),
        cert_file=str(cert_path),
        ca_chain_files=None,
    )
    assert signer is not None
    in_buf = io.BytesIO(base_pdf)
    writer = IncrementalPdfFileWriter(in_buf, strict=False)
    out_buf = io.BytesIO()
    signers.sign_pdf(
        writer,
        signers.PdfSignatureMetadata(field_name="BankSig1"),
        signer=signer,
        output=out_buf,
    )
    signed_bytes = out_buf.getvalue()

    # Without trust store -> PDF_SIG_UNTRUSTED_CA is contextual with confidence 0.40.
    untrusted_findings = analyze_pdf_signatures(signed_bytes)
    assert len(untrusted_findings) == 1
    assert untrusted_findings[0].code == "PDF_SIG_UNTRUSTED_CA"
    assert untrusted_findings[0].signal_class == "contextual"
    assert untrusted_findings[0].confidence == 0.40

    # With injected trust store PEM -> clean (0 findings!).
    trusted_findings = analyze_pdf_signatures(
        signed_bytes,
        trust_store_pem_path=str(cert_path),
    )
    assert trusted_findings == []

    def unsupported_signature(*args: object, **kwargs: object) -> None:
        raise ValueError("Unsupported signature algorithm")

    with monkeypatch.context() as patch:
        patch.setattr(
            "repody_fraud.detectors.pdf_signatures.validate_pdf_signature", unsupported_signature
        )
        unavailable = analyze_pdf_signatures(signed_bytes)
    assert len(unavailable) == 1
    assert unavailable[0].code == "PDF_SIG_UNVERIFIED"
    assert unavailable[0].signal_class == "contextual"

    # Mutate signed payload byte -> PDF_SIG_INVALID (hard, confidence 0.98).
    tampered_bytes = signed_bytes.replace(b"100.00", b"900.00", 1)
    tampered_findings = analyze_pdf_signatures(tampered_bytes)
    assert any(
        f.code == "PDF_SIG_INVALID" and f.signal_class == "hard" and f.confidence == 0.98
        for f in tampered_findings
    )

    # Shadow Attack Replace vector: AcroForm field /V="100.00" vs /AP /N drawing "9900.00".
    pdf_ap = pikepdf.open(io.BytesIO(base_pdf))
    ap_stream = pdf_ap.make_stream(b"BT /F1 12 Tf 0 0 Td (9900.00) Tj ET")
    ap_stream["/Type"] = pikepdf.Name.XObject
    ap_stream["/Subtype"] = pikepdf.Name.Form
    ap_stream["/BBox"] = pikepdf.Array([0, 0, 100, 20])
    field_dict = pdf_ap.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name.Annot,
            Subtype=pikepdf.Name.Widget,
            FT=pikepdf.Name.Tx,
            T="TotalAmount",
            V="100.00",
            Rect=pikepdf.Array([72, 680, 172, 700]),
            AP=pikepdf.Dictionary(N=ap_stream),
        )
    )
    pdf_ap.pages[0].obj["/Annots"] = pikepdf.Array([field_dict])
    pdf_ap.Root["/AcroForm"] = pikepdf.Dictionary(Fields=pikepdf.Array([field_dict]))
    ap_buf = io.BytesIO()
    pdf_ap.save(ap_buf)

    ap_writer = IncrementalPdfFileWriter(io.BytesIO(ap_buf.getvalue()), strict=False)
    ap_signed = io.BytesIO()
    signers.sign_pdf(
        ap_writer,
        signers.PdfSignatureMetadata(field_name="BankSig2"),
        signer=signer,
        output=ap_signed,
    )
    shadow_findings = analyze_pdf_signatures(
        ap_signed.getvalue(),
        trust_store_pem_path=str(cert_path),
    )
    assert any(
        f.code == "PDF_SIG_SHADOW_ATTACK"
        and f.signal_class == "hard"
        and f.confidence == 0.98
        and f.evidence_data is not None
        and f.evidence_data.get("attack_vector") == "acroform_ap_mismatch"
        for f in shadow_findings
    )


# ---------------------------------------------------------------------------
# 6. pdf_revision_diff.py tests
# ---------------------------------------------------------------------------


def test_pdf_revision_diff_detects_consecutive_numeric_alteration_and_benign_signature(
    tmp_path: Path,
) -> None:
    # Build 3 revisions: rev1 ("TOTAL 120.00") -> rev2 (overlays "9999.00") -> rev3 (re-appends harmless stream).
    rev1 = _make_text_pdf(b"BT /F1 12 Tf 72 720 Td (TOTAL 120.00) Tj ET")
    buf = io.BytesIO(rev1)
    w1 = IncrementalPdfFileWriter(buf, strict=False)
    s2 = w1.add_object(
        generic.StreamObject(
            stream_data=b"q 1 1 1 rg 105 712 80 20 re f Q BT /F1 12 Tf 110 720 Td (9999.00) Tj ET"
        )
    )
    w1.add_stream_to_page(0, s2)
    w1.write_in_place()

    # Rev 3 adds another incremental update without reverting.
    buf2 = io.BytesIO(buf.getvalue())
    w2 = IncrementalPdfFileWriter(buf2, strict=False)
    s3 = w2.add_object(generic.StreamObject(stream_data=b""))
    w2.add_stream_to_page(0, s3)
    w2.write_in_place()

    res = analyze_pdf_revision_diff(buf2.getvalue())
    amount_hits = [f for f in res.findings if f.code == "PDF_REVISION_AMOUNT_ALTERED"]
    assert amount_hits
    assert amount_hits[0].signal_class == "hard"
    assert amount_hits[0].confidence == 0.96
    assert amount_hits[0].evidence_data is not None
    assert amount_hits[0].evidence_data["kind"] == "revision_diff_summary"
    assert amount_hits[0].evidence_data["revision_count"] == 3
    assert len(res.evidence) >= 1

    # Benign signature revision (no text/content alteration) -> contextual, NOT hard.
    cert_path, key_path = _make_self_signed_cert_and_key(tmp_path)
    signer = signers.SimpleSigner.load(key_file=str(key_path), cert_file=str(cert_path))
    assert signer is not None
    sig_out = io.BytesIO()
    signers.sign_pdf(
        IncrementalPdfFileWriter(io.BytesIO(rev1), strict=False),
        signers.PdfSignatureMetadata(field_name="BenignSig"),
        signer=signer,
        output=sig_out,
    )
    sig_diff = analyze_pdf_revision_diff(sig_out.getvalue())
    assert all(f.signal_class != "hard" for f in sig_diff.findings)
    assert any(
        f.code == "PDF_REVISION_BENIGN_SIGNATURE" and f.signal_class == "contextual"
        for f in sig_diff.findings
    )


# ---------------------------------------------------------------------------
# 7. c2pa_provenance.py tests
# ---------------------------------------------------------------------------


def test_c2pa_nested_ingredients_v2_actions_validation_state_and_embedded_images(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest_store = {
        "active_manifest": "urn:uuid:outer",
        "manifests": {
            "urn:uuid:outer": {
                "assertions": [
                    {
                        "label": "c2pa.actions.v2",
                        "data": {
                            "actions": [
                                {"action": "c2pa.placed"},
                            ]
                        },
                    }
                ],
                "ingredients": [
                    {
                        "title": "ai-portrait.jpg",
                        "active_manifest": "urn:uuid:inner-ai",
                    }
                ],
            },
            "urn:uuid:inner-ai": {
                "assertions": [
                    {
                        "label": "c2pa.actions.v2",
                        "data": {
                            "actions": [
                                {
                                    "action": "c2pa.created",
                                    "digitalSourceType": (
                                        "http://cv.iptc.org/newscodes/digitalsourcetype/"
                                        "compositeWithTrainedAlgorithmicMedia"
                                    ),
                                }
                            ]
                        },
                    }
                ]
            },
        },
    }

    findings = evaluate_c2pa_manifest(manifest_store, validation_state="Invalid")
    by_code = {f.code: f for f in findings}
    assert set(by_code.keys()) == {
        "C2PA_MANIFEST_UNVERIFIED",
        "C2PA_AI_GENERATED_MEDIA",
        "C2PA_EDITED_PROVENANCE",
    }
    assert by_code["C2PA_MANIFEST_UNVERIFIED"].signal_class == "contextual"
    assert by_code["C2PA_AI_GENERATED_MEDIA"].signal_class == "contextual"
    failed_binding = {
        **manifest_store,
        "validation_results": {
            "activeManifest": {"failure": [{"code": "assertion.dataHash.mismatch"}]}
        },
    }
    assert (
        evaluate_c2pa_manifest(failed_binding, validation_state="Invalid")[0].signal_class == "hard"
    )
    untrusted = {**manifest_store, "validation_status": [{"code": "signingCredential.untrusted"}]}
    assert all(f.signal_class == "contextual" for f in evaluate_c2pa_manifest(untrusted))
    assert by_code["C2PA_AI_GENERATED_MEDIA"].evidence_data is not None
    assert by_code["C2PA_AI_GENERATED_MEDIA"].evidence_data["detected_in_ingredient"] is True

    # Verify embedded PDF image XObjects are scanned via analyze_c2pa_provenance.
    class FakeReader:
        def __enter__(self) -> FakeReader:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def get_validation_state(self) -> str:
            return "Valid"

        def json(self) -> str:
            return json.dumps(manifest_store)

    def fake_try_create(format_or_path: str, stream: Any, manifest_data: Any, context: Any) -> Any:
        assert manifest_data is None
        assert context is not None
        if format_or_path == "image/jpeg":
            return FakeReader()
        return None

    import c2pa as c2pa_mod

    monkeypatch.setattr(c2pa_mod.Reader, "try_create", staticmethod(fake_try_create))
    emb = EmbeddedImageInfo(
        page=2,
        raw_bytes=b"\xff\xd8\xff\xd9",
        mime_type="image/jpeg",
        width=200,
        height=200,
        bbox=(0.1, 0.2, 0.4, 0.5),
        name="ImPortrait",
    )
    emb_findings = analyze_c2pa_provenance(
        b"%PDF-1.7\n",
        "application/pdf",
        embedded_images=[emb],
    )
    assert any(f.code == "C2PA_AI_GENERATED_MEDIA" and f.page == 2 for f in emb_findings)


# ---------------------------------------------------------------------------
# 8. fingerprint.py tests (256-bit DCT PDQ, 8-way dihedral, ONNX helper)
# ---------------------------------------------------------------------------


def test_fingerprint_pdq_256bit_stability_rotation_invariance_and_onnx_helper() -> None:
    # Build a distinctive asymmetric document-like image (strong low-frequency layout structure).
    img = Image.new("RGB", (320, 320), color=(250, 250, 250))
    draw = ImageDraw.Draw(img)
    draw.rectangle([(16, 16), (304, 72)], fill=(20, 40, 110))
    draw.rectangle([(16, 96), (160, 190)], fill=(180, 35, 35))
    draw.rectangle([(200, 210), (300, 300)], fill=(30, 140, 75))
    draw.line([(20, 260), (180, 260)], fill=(10, 10, 10), width=8)
    rgb = np.asarray(img, dtype=np.uint8)

    pdq_orig = compute_pdq_bits(rgb)
    assert len(pdq_orig) == 256
    assert set(pdq_orig) <= {"0", "1"}

    # JPEG recompression stability (small Hamming distance).
    jbuf = io.BytesIO()
    img.save(jbuf, format="JPEG", quality=75)
    jbuf.seek(0)
    rgb_recomp = np.asarray(Image.open(jbuf).convert("RGB"), dtype=np.uint8)
    pdq_recomp = compute_pdq_bits(rgb_recomp)
    assert hamming_distance_bits(pdq_orig, pdq_recomp) <= 12

    # 8-way dihedral rotation & flip invariance.
    dihedral = compute_pdq_dihedral_bits(rgb)
    assert len(dihedral) == 8
    for transformed in (
        np.rot90(rgb, 1),
        np.rot90(rgb, 2),
        np.rot90(rgb, 3),
        np.fliplr(rgb),
        np.flipud(rgb),
    ):
        t_bits = compute_pdq_bits(transformed)
        assert min_pdq_dihedral_distance(dihedral, t_bits) <= 4

    # Distinct image produces distant PDQ hash.
    other = Image.new("RGB", (320, 320), color=(250, 250, 250))
    odraw = ImageDraw.Draw(other)
    odraw.ellipse([(40, 40), (280, 280)], fill=(15, 15, 15))
    pdq_other = compute_pdq_bits(np.asarray(other, dtype=np.uint8))
    assert hamming_distance_bits(pdq_orig, pdq_other) >= 40

    # Backwards-compatible page hashing.
    fp = compute_page_hashes(rgb, page=1)
    assert len(fp.phash_bits) == 64
    assert len(fp.dhash_bits) == 64

    pdf_bytes = _make_text_pdf(b"BT /F1 12 Tf 72 720 Td (TEMPLATE) Tj ET")
    doc_fps = compute_document_fingerprints(pdf_bytes, "application/pdf")
    assert len(doc_fps) == 1

    # ONNX embedding helper with stub session (returns L2-normalized vector) & None guard.
    class _FakeInput:
        name = "pixel_values"
        shape = (1, 3, 224, 224)

    class _FakeSession:
        def get_inputs(self) -> list[_FakeInput]:
            return [_FakeInput()]

        def run(self, _outputs: Any, feed: dict[str, np.ndarray]) -> list[np.ndarray]:
            arr = feed["pixel_values"]
            assert arr.shape == (1, 3, 224, 224)
            return [np.array([[3.0, 4.0, 0.0, 0.0]], dtype=np.float32)]

    emb = compute_visual_embedding_onnx(rgb, _FakeSession())
    assert emb is not None
    assert len(emb) == 4
    assert pytest.approx(sum(x * x for x in emb), abs=1e-4) == 1.0
    assert compute_visual_embedding_onnx(rgb, None) is None
