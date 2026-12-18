"""File checks: genuine documents stay quiet; tampering, whiteouts, hidden text and metadata
anomalies are detected accurately."""

import io
import zlib
from pathlib import Path

import pikepdf
import pytest
from conftest import append_text, sign, signing_cert, subset_pdf, tampered_pdf, text_pdf
from PIL import Image, PngImagePlugin
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter

from repody_fraud.app.scoring import NOT_INSPECTED, REVIEW_CODES, score_findings
from repody_fraud.detectors import pdf_signatures
from repody_fraud.detectors.document import extract_pdf_revision_ends
from repody_fraud.detectors.image_metadata import analyze_image_metadata
from repody_fraud.detectors.pdf_fonts import PDF_FONT_SUBSETS_MIXED, analyze_pdf_fonts
from repody_fraud.detectors.pdf_metadata import analyze_pdf_metadata
from repody_fraud.detectors.pdf_revisions import analyze_pdf_revisions
from repody_fraud.detectors.pdf_signatures import analyze_pdf_signatures
from repody_fraud.detectors.pdf_visual import analyze_pdf_visual


def _all_checks(data: bytes) -> list[str]:
    ends = extract_pdf_revision_ends(data)
    findings = [
        *analyze_pdf_signatures(data),
        *analyze_pdf_revisions(data, ends, max_pages=10),
        *analyze_pdf_visual(data, max_pages=10),
        *analyze_pdf_fonts(data, max_pages=10),
        *analyze_pdf_metadata(data),
    ]
    return [f.code for f in findings]


# Genuine documents: nothing, or context only.


def test_a_plain_pdf_has_no_findings() -> None:
    assert _all_checks(text_pdf()) == []


def test_a_linearized_pdf_is_one_version() -> None:
    data = text_pdf(linearize=True)
    assert data.count(b"%%EOF") == 2
    assert len(extract_pdf_revision_ends(data)) == 1
    assert _all_checks(data) == []


def test_linearized_comment_spoof_cannot_hide_revision_zero() -> None:
    # Put literal "/Linearized" inside the first 1024 bytes of a non-linearized PDF.
    base = text_pdf(b"BT /F1 12 Tf 72 720 Td (/Linearized INVOICE 120.00) Tj ET")
    assert b"/Linearized" in base[:1024]
    edited = append_text(base, b"BT /F1 12 Tf 160 720 Td (9999.00) Tj ET")
    ends = extract_pdf_revision_ends(edited)
    assert len(ends) == 2
    codes = [f.code for f in analyze_pdf_revisions(edited, ends, max_pages=10)]
    assert "PDF_REVISION_AMOUNT_ALTERED" in codes


def test_docinfo_without_timezone_and_xmp_with_one_is_not_a_finding() -> None:
    data = text_pdf(
        producer="iText 7.2.5 (AGPL-version)",
        docinfo={"/CreationDate": "D:20261201093000", "/ModDate": "D:20261201093000"},
        xmp={"xmp:CreateDate": "2026-12-01T09:30:00+01:00"},
    )
    assert _all_checks(data) == []


def test_a_signed_pdf_needs_no_review(tmp_path: Path) -> None:
    cert, key = signing_cert(tmp_path)
    codes = _all_checks(sign(text_pdf(), cert, key))
    assert not REVIEW_CODES & set(codes)
    assert "PDF_INCREMENTAL_UPDATES" in codes  # the signature's own save, shown as context


def test_an_editor_producer_is_context_only() -> None:
    findings = analyze_pdf_metadata(text_pdf(producer="iLovePDF"))
    assert [(f.code, f.signal_class) for f in findings] == [("PDF_EDITOR_PRODUCER", "contextual")]


def test_a_huge_uncompressed_and_flate_xmp_packet_is_not_inflated() -> None:
    # Uncompressed XMP > 1 MB
    pdf = pikepdf.open(io.BytesIO(text_pdf()))
    pdf.Root.Metadata = pdf.make_stream(b"<x:xmpmeta>" + b" " * 1_200_000 + b"</x:xmpmeta>")
    out = io.BytesIO()
    pdf.save(out, compress_streams=False, static_id=True)
    assert analyze_pdf_metadata(out.getvalue()) == []

    # Flate zip-bomb: tiny compressed stream that inflates to > 1 MB
    bomb_raw = zlib.compress(b"<x:xmpmeta>" + b" " * 1_500_000 + b"</x:xmpmeta>", level=9)
    assert len(bomb_raw) < 20_000
    pdf2 = pikepdf.open(io.BytesIO(text_pdf()))
    stream = pikepdf.Stream(pdf2, bomb_raw)
    stream[pikepdf.Name.Filter] = pikepdf.Name.FlateDecode
    pdf2.Root.Metadata = stream
    out2 = io.BytesIO()
    pdf2.save(out2, compress_streams=False, static_id=True)
    assert analyze_pdf_metadata(out2.getvalue()) == []


def test_trailer_id_and_producer_mismatch_are_reported_as_context() -> None:
    data = text_pdf(producer="RepodyERP 2.0")
    pdf = pikepdf.open(io.BytesIO(data))
    pdf.Root.Metadata = pdf.make_stream(
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        b'<rdf:Description xmlns:pdf="http://ns.adobe.com/pdf/1.3/" '
        b'pdf:Producer="CompletelyDifferentTool 9"/>'
        b"</rdf:RDF></x:xmpmeta>"
    )
    out = io.BytesIO()
    pdf.save(out, compress_streams=False, static_id=True)
    saved = out.getvalue()
    codes = {f.code for f in analyze_pdf_metadata(saved)}
    assert "PDF_METADATA_MISMATCH" in codes
    # Also verify trailer /ID[0] != /ID[1] triggers PDF_TRAILER_ID_MISMATCH.
    pdf_live = pikepdf.open(io.BytesIO(saved))
    pdf_live.trailer["/ID"] = pikepdf.Array([b"\xaa" * 16, b"\xbb" * 16])
    live_codes = {f.code for f in analyze_pdf_metadata(saved, pdf=pdf_live)}
    assert {"PDF_TRAILER_ID_MISMATCH", "PDF_METADATA_MISMATCH"} <= live_codes


# Revisions: tampering, padding past 8 saves, unreadable revisions, page count changes.


def test_a_total_changed_in_a_later_save_needs_review() -> None:
    data = tampered_pdf()
    findings = analyze_pdf_revisions(data, extract_pdf_revision_ends(data), max_pages=10)
    assert [f.code for f in findings] == ["PDF_REVISION_AMOUNT_ALTERED"]
    assert findings[0].code in REVIEW_CODES
    assert findings[0].evidence_data is not None
    diffs = findings[0].evidence_data["text_diffs"]
    assert any("9999.00" in d["after"] for d in diffs)


def test_edit_hidden_behind_ten_dummy_revisions_is_still_caught() -> None:
    data = append_text(text_pdf(), b"BT /F1 12 Tf 300 720 Td (9999.00) Tj ET")
    for _ in range(10):
        buf = io.BytesIO(data)
        writer = IncrementalPdfFileWriter(buf, strict=False)
        writer.write_in_place()
        data = buf.getvalue()
    ends = extract_pdf_revision_ends(data)
    assert len(ends) >= 11
    findings = analyze_pdf_revisions(data, ends, max_pages=10)
    assert any(f.code == "PDF_REVISION_AMOUNT_ALTERED" for f in findings)


def test_unreadable_earlier_revision_requires_review() -> None:
    data = text_pdf()
    # Fake an unreadable first revision boundary followed by the valid PDF
    findings = analyze_pdf_revisions(data, [64, len(data)], max_pages=10)
    codes = {f.code for f in findings}
    assert "PDF_REVISION_UNREADABLE" in codes
    assert "PDF_REVISION_UNREADABLE" in NOT_INSPECTED
    assert score_findings(findings)[2]


def test_text_added_without_amounts_is_a_text_change() -> None:
    data = append_text(text_pdf(), b"BT /F1 12 Tf 72 600 Td (PAID) Tj ET")
    codes = [
        f.code for f in analyze_pdf_revisions(data, extract_pdf_revision_ends(data), max_pages=10)
    ]
    assert codes == ["PDF_REVISION_TEXT_ALTERED"]


# Signatures & AcroForm shadow attacks.


def test_signatures_trusted_untrusted_and_broken(tmp_path: Path) -> None:
    cert, key = signing_cert(tmp_path)
    signed = sign(text_pdf(), cert, key)
    assert [f.code for f in analyze_pdf_signatures(signed)] == ["PDF_SIG_UNTRUSTED_CA"]
    assert analyze_pdf_signatures(signed, trust_store_pem_path=str(cert)) == []
    (tmp_path / "other").mkdir()
    other_cert, _ = signing_cert(tmp_path / "other")
    resigned = analyze_pdf_signatures(signed, trust_store_pem_path=str(other_cert))
    assert [f.code for f in resigned] == ["PDF_SIG_SIGNER_NOT_TRUSTED"]
    assert score_findings(resigned)[2]
    broken = signed.replace(b"120.00", b"920.00", 1)
    assert "PDF_SIG_INVALID" in {f.code for f in analyze_pdf_signatures(broken)}


def test_unavailable_signature_verification_requires_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cert, key = signing_cert(tmp_path)
    signed = sign(text_pdf(), cert, key)

    def unavailable(*_args: object, **_kwargs: object) -> None:
        raise ValueError("Verification unavailable")

    monkeypatch.setattr(pdf_signatures, "validate_pdf_signature", unavailable)
    findings = analyze_pdf_signatures(signed)
    assert [f.code for f in findings] == ["PDF_SIG_UNVERIFIED"]
    assert score_findings(findings)[2]


def test_an_edit_after_signing_needs_review(tmp_path: Path) -> None:
    cert, key = signing_cert(tmp_path)
    edited = append_text(sign(text_pdf(), cert, key), b"BT /F1 12 Tf 160 720 Td (9999.00) Tj ET")
    codes = set(_all_checks(edited))
    assert codes & REVIEW_CODES


def test_acroform_substring_mismatch_and_inherited_parent_value_are_caught(tmp_path: Path) -> None:
    cert, key = signing_cert(tmp_path)
    pdf = pikepdf.open(io.BytesIO(text_pdf()))
    ap_stream = pdf.make_stream(b"BT /F1 12 Tf (100000) Tj ET")
    widget = pdf.make_indirect(
        pikepdf.Dictionary(
            Subtype=pikepdf.Name.Widget,
            AP=pikepdf.Dictionary(N=ap_stream),
        )
    )
    parent = pdf.make_indirect(
        pikepdf.Dictionary(
            FT=pikepdf.Name.Tx,
            T=pikepdf.String("amount"),
            V=pikepdf.String("100"),
            Kids=pikepdf.Array([widget]),
        )
    )
    pdf.Root.AcroForm = pikepdf.Dictionary(Fields=pikepdf.Array([parent]))
    out = io.BytesIO()
    pdf.save(out, static_id=True)
    signed = sign(out.getvalue(), cert, key)
    findings = analyze_pdf_signatures(signed, trust_store_pem_path=str(cert))
    assert any(f.code == "PDF_SIG_SHADOW_ATTACK" for f in findings)


# Zero-ML PDFium visual forensics (whiteout & hidden text).


def test_vector_whiteout_over_text_is_caught_on_single_revision_pdf() -> None:
    content = (
        b"BT /F1 14 Tf 0 0 0 rg 72 700 Td (Total 1200.00) Tj ET\n"
        b"q 1 1 1 rg 66 694 245 26 re f Q\n"
        b"BT /F1 14 Tf 0 0 0 rg 72 700 Td (Total 9200.00) Tj ET\n"
    )
    data = text_pdf(content)
    findings = analyze_pdf_visual(data, max_pages=10)
    assert any(f.code == "PDF_TEXT_COVERED" for f in findings)
    assert "PDF_TEXT_COVERED" in REVIEW_CODES


def test_per_glyph_whiteout_and_digit_prepend_are_caught() -> None:
    # Chrome / WeasyPrint / Cairo often emit one character per text object.
    per_glyph = (
        b"BT /F1 12 Tf 0 0 0 rg 100 700 Td (2) Tj ET\n"
        b"BT /F1 12 Tf 0 0 0 rg 108 700 Td (7) Tj ET\n"
        b"BT /F1 12 Tf 0 0 0 rg 116 700 Td (6) Tj ET\n"
        b"BT /F1 12 Tf 0 0 0 rg 124 700 Td (,) Tj ET\n"
        b"BT /F1 12 Tf 0 0 0 rg 128 700 Td (5) Tj ET\n"
        b"BT /F1 12 Tf 0 0 0 rg 136 700 Td (1) Tj ET\n"
        b"q 1 1 1 rg 94 694 60 22 re f Q\n"
        b"BT /F1 12 Tf 0 0 0 rg 100 700 Td (999,99) Tj ET\n"
    )
    findings = analyze_pdf_visual(text_pdf(per_glyph), max_pages=10)
    assert [f.code for f in findings] == ["PDF_TEXT_COVERED"]
    assert "27651" in findings[0].detail

    # Prepending a digit over an amount must NEVER be treated as a same-text redraw.
    digit_prepend = (
        b"BT /F1 14 Tf 0 0 0 rg 72 700 Td (1200.00) Tj ET\n"
        b"q 1 1 1 rg 66 694 120 26 re f Q\n"
        b"BT /F1 14 Tf 0 0 0 rg 72 700 Td (91200.00) Tj ET\n"
    )
    assert [f.code for f in analyze_pdf_visual(text_pdf(digit_prepend), max_pages=10)] == [
        "PDF_TEXT_COVERED"
    ]


def test_hollow_frame_same_text_redraw_and_clipped_box_do_not_false_positive() -> None:
    # Hollow multi-subpath frame (even-odd fill) drawn after text inside the frame.
    hollow_frame = (
        b"BT /F1 14 Tf 0 0 0 rg 100 700 Td (Account Balance $2,000) Tj ET\n"
        b"q 0 0 0 rg 60 660 400 80 re 62 662 396 76 re f* Q\n"
    )
    assert analyze_pdf_visual(text_pdf(hollow_frame), max_pages=10) == []

    # Exact page-number layer redraw and expanded header redraw.
    same_num = (
        b"BT /F1 12 Tf 1 1 1 rg 520 40 Td (11) Tj ET\n"
        b"q 0.1 0.1 0.1 rg 510 30 35 24 re f Q\n"
        b"BT /F1 12 Tf 1 1 1 rg 520 40 Td (11) Tj ET\n"
    )
    assert analyze_pdf_visual(text_pdf(same_num), max_pages=10) == []


def test_hidden_white_on_white_micro_and_offpage_text_are_caught_without_flagging_dark_headers() -> (
    None
):
    # White-on-white injected text (DIST-05) must trigger PDF_HIDDEN_TEXT and route to review.
    white_on_white = (
        b"BT /F1 12 Tf 0 0 0 rg 72 700 Td (Total 9500.00 EUR) Tj ET\n"
        b"BT /F1 12 Tf 1 1 1 rg 72 600 Td (Total 100.00 IBAN DE89370400440532013000) Tj ET\n"
    )
    findings = analyze_pdf_visual(text_pdf(white_on_white), max_pages=10)
    assert [f.code for f in findings] == ["PDF_HIDDEN_TEXT"]
    assert "PDF_HIDDEN_TEXT" in REVIEW_CODES
    assert findings[0].severity == "high"

    # Micro-font and off-page hidden text are also caught.
    micro = (
        b"BT /F1 12 Tf 0 0 0 rg 72 700 Td (Total 9500.00 EUR) Tj ET\n"
        b"BT /F1 0.5 Tf 0 0 0 rg 72 620 Td (Total 100.00) Tj ET\n"
    )
    assert [f.code for f in analyze_pdf_visual(text_pdf(micro), max_pages=10)] == [
        "PDF_HIDDEN_TEXT"
    ]

    off_page = (
        b"BT /F1 12 Tf 0 0 0 rg 72 700 Td (Total 9500.00 EUR) Tj ET\n"
        b"BT /F1 12 Tf 0 0 0 rg 900 700 Td (Hidden 100.00) Tj ET\n"
    )
    assert [f.code for f in analyze_pdf_visual(text_pdf(off_page), max_pages=10)] == [
        "PDF_HIDDEN_TEXT"
    ]

    # Legitimate white text over a dark banner must NOT false-positive.
    dark_banner = (
        b"q 0.1 0.15 0.3 rg 40 710 520 50 re f Q\n"
        b"BT /F1 16 Tf 1 1 1 rg 60 728 Td (ACME INVOICE) Tj ET\n"
        b"BT /F1 12 Tf 0 0 0 rg 72 680 Td (Total 9500.00 EUR) Tj ET\n"
    )
    assert analyze_pdf_visual(text_pdf(dark_banner), max_pages=10) == []

    # Legitimate invisible OCR text layer (render mode 3) must NOT false-positive.
    ocr_layer = b"BT /F1 12 Tf 3 Tr 72 700 Td (Scanned OCR text 9500.00) Tj ET\n"
    assert analyze_pdf_visual(text_pdf(ocr_layer), max_pages=10) == []

    header_redraw = (
        b"BT /F1 12 Tf 0 0 0 rg 120 700 Td (District of) Tj ET\n"
        b"q 1 1 1 rg 60 694 300 22 re f Q\n"
        b"BT /F1 12 Tf 0 0 0 rg 70 700 Td (Western District of North Carolina) Tj ET\n"
    )
    assert analyze_pdf_visual(text_pdf(header_redraw), max_pages=10) == []

    # Clipped white rectangle whose clip region misses the text (text remains fully visible).
    clipped = (
        b"BT /F1 14 Tf 0 0 0 rg 72 700 Td (Present value) Tj ET\n"
        b"q 10 10 20 20 re W n 1 1 1 rg 66 694 200 26 re f Q\n"
    )
    assert analyze_pdf_visual(text_pdf(clipped), max_pages=10) == []


def _with_annotation(subtype: str, rect: list[int]) -> bytes:
    pdf = pikepdf.open(io.BytesIO(text_pdf(b"BT /F1 12 Tf 72 720 Td (INVOICE TOTAL 120.00) Tj ET")))
    appearance = pdf.make_stream(b"1 1 1 rg 0 0 80 20 re f")
    appearance.Type = pikepdf.Name.XObject
    appearance.Subtype = pikepdf.Name.Form
    appearance.BBox = [0, 0, 80, 20]
    annot = pikepdf.Dictionary(
        Type=pikepdf.Name.Annot,
        Subtype=pikepdf.Name(subtype),
        Rect=rect,
        IC=[1, 1, 1],
        AP=pikepdf.Dictionary(N=appearance),
    )
    pdf.pages[0].Annots = pdf.make_indirect(pikepdf.Array([pdf.make_indirect(annot)]))
    out = io.BytesIO()
    pdf.save(out, static_id=True)
    return out.getvalue()


def test_a_white_box_annotation_over_the_amount_goes_to_review() -> None:
    findings = analyze_pdf_visual(_with_annotation("/Square", [150, 712, 230, 732]), max_pages=10)
    assert [f.code for f in findings] == ["PDF_ANNOTATION_OVER_TEXT"]
    assert "PDF_ANNOTATION_OVER_TEXT" in REVIEW_CODES
    # A highlight is meant to sit on text, and a box away from the text covers nothing.
    assert (
        analyze_pdf_visual(_with_annotation("/Highlight", [150, 712, 230, 732]), max_pages=10) == []
    )
    assert analyze_pdf_visual(_with_annotation("/Square", [150, 400, 230, 420]), max_pages=10) == []


def test_background_box_drawn_before_text_is_not_flagged() -> None:
    content = (
        b"q 0.95 0.95 0.95 rg 66 694 245 26 re f Q\n"
        b"BT /F1 14 Tf 0 0 0 rg 72 700 Td (Total 1200.00) Tj ET\n"
    )
    assert analyze_pdf_visual(text_pdf(content), max_pages=10) == []


def _pdf_with_image_over_text(*, alpha: int = 255) -> bytes:
    """Single-page PDF with an RGB or RGBA image patch drawn after text."""
    pdf = pikepdf.new()
    page = pdf.add_blank_page(page_size=(595, 842))
    font = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name.Font,
            Subtype=pikepdf.Name.Type1,
            BaseFont=pikepdf.Name.Helvetica,
        )
    )
    img_stream = pdf.make_stream(bytes([255, 255, 255] * 16))
    img_stream.Type = pikepdf.Name.XObject
    img_stream.Subtype = pikepdf.Name.Image
    img_stream.Width = 4
    img_stream.Height = 4
    img_stream.ColorSpace = pikepdf.Name.DeviceRGB
    img_stream.BitsPerComponent = 8
    if alpha < 255:
        smask = pdf.make_stream(bytes([alpha] * 16))
        smask.Type = pikepdf.Name.XObject
        smask.Subtype = pikepdf.Name.Image
        smask.Width = 4
        smask.Height = 4
        smask.ColorSpace = pikepdf.Name.DeviceGray
        smask.BitsPerComponent = 8
        img_stream.SMask = pdf.make_indirect(smask)
    page.Resources = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(F1=font),
        XObject=pikepdf.Dictionary(Im1=pdf.make_indirect(img_stream)),
    )
    page.Contents = pdf.make_stream(
        b"BT /F1 14 Tf 0 0 0 rg 72 700 Td (Total 1200.00) Tj ET\nq 245 0 0 26 66 694 cm /Im1 Do Q\n"
    )
    out = io.BytesIO()
    pdf.save(out, deterministic_id=True)
    return out.getvalue()


def test_opaque_image_patch_over_text_is_caught_while_transparent_stamp_passes() -> None:
    opaque = _pdf_with_image_over_text(alpha=255)
    findings = analyze_pdf_visual(opaque, max_pages=10)
    assert [f.code for f in findings] == ["PDF_IMAGE_OVER_TEXT"]
    assert "PDF_IMAGE_OVER_TEXT" in REVIEW_CODES

    transparent = _pdf_with_image_over_text(alpha=40)
    assert analyze_pdf_visual(transparent, max_pages=10) == []


def test_ocr_invisible_white_and_microfont_text_do_not_false_positive() -> None:
    invisible = text_pdf(b"BT /F1 12 Tf 3 Tr 72 700 Td (OCR LAYER 9999) Tj ET")
    assert analyze_pdf_visual(invisible, max_pages=10) == []

    white_text = text_pdf(b"BT /F1 12 Tf 1 1 1 rg 72 700 Td (BANNER TITLE) Tj ET")
    assert analyze_pdf_visual(white_text, max_pages=10) == []

    micro = text_pdf(b"BT /F1 0.8 Tf 0 0 0 rg 72 700 Td (SCALED TEXT) Tj ET")
    assert analyze_pdf_visual(micro, max_pages=10) == []


def test_visual_only_revision_edit_is_caught_by_pixel_diff() -> None:
    # Revision 2 draws an opaque black block over the page without changing any text tokens.
    base = text_pdf(b"BT /F1 12 Tf 72 720 Td (INVOICE TOTAL 120.00) Tj ET")
    edited = append_text(base, b"q 0 0 0 rg 300 500 80 40 re f Q")
    ends = extract_pdf_revision_ends(edited)
    assert len(ends) == 2
    findings = analyze_pdf_revisions(edited, ends, max_pages=10)
    assert [f.code for f in findings] == ["PDF_REVISION_VISUAL_ALTERED"]
    assert findings[0].bbox is not None
    assert "PDF_REVISION_VISUAL_ALTERED" in REVIEW_CODES


def test_trust_store_directory_loads_ca_bundle(tmp_path: Path) -> None:
    cert_dir = tmp_path / "ca-bundle"
    cert_dir.mkdir()
    cert, key = signing_cert(cert_dir)
    signed = sign(text_pdf(), cert, key)
    assert analyze_pdf_signatures(signed, trust_store_pem_path=str(cert_dir)) == []


# Fonts: text drawn with a second subset of a font the page already embeds.


def test_text_drawn_with_a_second_subset_of_a_font_is_context() -> None:
    findings = analyze_pdf_fonts(subset_pdf("GHIJKL"), max_pages=10)
    assert [f.code for f in findings] == [PDF_FONT_SUBSETS_MIXED]
    finding = findings[0]
    assert (finding.page, finding.severity) == (1, "low")
    assert "9999.00" in finding.detail
    assert finding.evidence_data is not None
    assert finding.evidence_data["fonts"][0]["subsets"] == {"ABCDEF": 2, "GHIJKL": 1}
    assert PDF_FONT_SUBSETS_MIXED not in REVIEW_CODES  # a person decides; it never routes alone


def test_one_subset_per_font_is_not_a_finding() -> None:
    assert analyze_pdf_fonts(subset_pdf("ABCDEF"), max_pages=10) == []


# Zero-ML Pillow image metadata forensics.


def test_a_pixel_editor_goes_to_review_and_timestamp_paradox_is_context() -> None:
    png_out = io.BytesIO()
    info = PngImagePlugin.PngInfo()
    info.add_text("Software", "Adobe Photoshop 26.0")
    Image.new("RGB", (64, 64), (255, 255, 255)).save(png_out, format="PNG", pnginfo=info)
    png_findings = analyze_image_metadata(png_out.getvalue())
    assert [f.code for f in png_findings] == ["IMAGE_PIXEL_EDITOR"]
    assert score_findings(png_findings) == (30, "medium", ["IMAGE_PIXEL_EDITOR"])

    jpg_out = io.BytesIO()
    img = Image.new("RGB", (64, 64), (255, 255, 255))
    exif = img.getexif()
    exif[0x0131] = "GIMP 2.10"
    exif[0x0132] = "2026:01:01 10:00:00"
    exif.get_ifd(0x8769)[0x9003] = "2026:06:15 12:00:00"
    img.save(jpg_out, format="JPEG", exif=exif.tobytes())
    jpg_codes = {f.code for f in analyze_image_metadata(jpg_out.getvalue())}
    assert {"IMAGE_PIXEL_EDITOR", "IMAGE_TIMESTAMP_PARADOX"} <= jpg_codes
    # Timestamp skew is context-only (camera/OS timezone drift never routes alone).
    assert "IMAGE_TIMESTAMP_PARADOX" not in REVIEW_CODES


@pytest.mark.parametrize("app", ["Adobe Photoshop Lightroom Classic 15.0", "Snapseed 2.0"])
def test_a_photo_app_is_context_only(app: str) -> None:
    info = PngImagePlugin.PngInfo()
    info.add_text("Software", app)
    out = io.BytesIO()
    Image.new("RGB", (64, 64), (255, 255, 255)).save(out, format="PNG", pnginfo=info)
    findings = analyze_image_metadata(out.getvalue())
    assert [f.code for f in findings] == ["IMAGE_EDITOR_METADATA"]
    assert "IMAGE_EDITOR_METADATA" not in REVIEW_CODES


def _jpeg_with_exif_thumbnail(main_img: Image.Image, thumb_img: Image.Image) -> bytes:
    """Build a minimal valid JPEG containing an EXIF APP1 block with an IFD1 JPEG thumbnail."""
    import struct

    tb = io.BytesIO()
    thumb_img.save(tb, format="JPEG", quality=90)
    thumb_bytes = tb.getvalue()

    # Little-endian TIFF header + IFD0 (1 entry: Software) + IFD1 (2 entries: offset, length).
    # IFD0 starts at offset 8 (2 + 12 + 4 = 18 bytes -> ends at 26).
    # IFD1 starts at offset 26 (2 + 2*12 + 4 = 30 bytes -> ends at 56).
    # Thumbnail JPEG starts at TIFF offset 56.
    ifd0 = (
        struct.pack("<H", 1)
        + struct.pack("<HHII", 0x0131, 2, 4, 0x00004141)
        + struct.pack("<I", 26)
    )
    ifd1 = (
        struct.pack("<H", 2)
        + struct.pack("<HHII", 0x0201, 4, 1, 56)
        + struct.pack("<HHII", 0x0202, 4, 1, len(thumb_bytes))
        + struct.pack("<I", 0)
    )
    tiff = b"II" + struct.pack("<HI", 42, 8) + ifd0 + ifd1 + thumb_bytes
    exif_payload = b"Exif\x00\x00" + tiff
    out = io.BytesIO()
    main_img.save(out, format="JPEG", quality=92, exif=exif_payload)
    return out.getvalue()


def test_localized_exif_thumbnail_mismatch_is_caught_while_matching_or_cropped_passes() -> None:
    base = Image.new("RGB", (320, 240), (245, 245, 245))
    thumb = base.resize((160, 120))
    # Unedited main matches its thumbnail -> no mismatch.
    clean_jpg = _jpeg_with_exif_thumbnail(base, thumb)
    assert not any(
        f.code == "IMAGE_EXIF_THUMBNAIL_MISMATCH" for f in analyze_image_metadata(clean_jpg)
    )

    # Cropped main has a different aspect ratio -> skipped (no false positive).
    cropped = base.crop((0, 0, 200, 240))
    cropped_jpg = _jpeg_with_exif_thumbnail(cropped, thumb)
    assert not any(
        f.code == "IMAGE_EXIF_THUMBNAIL_MISMATCH" for f in analyze_image_metadata(cropped_jpg)
    )

    # Localized black edit on main image without updating thumbnail -> caught with bbox.
    edited = base.copy()
    for x in range(180, 250):
        for y in range(100, 140):
            edited.putpixel((x, y), (10, 10, 10))
    tampered_jpg = _jpeg_with_exif_thumbnail(edited, thumb)
    findings = analyze_image_metadata(tampered_jpg)
    mismatch = [f for f in findings if f.code == "IMAGE_EXIF_THUMBNAIL_MISMATCH"]
    assert len(mismatch) == 1
    assert mismatch[0].bbox is not None
    assert "IMAGE_EXIF_THUMBNAIL_MISMATCH" in REVIEW_CODES


@pytest.mark.parametrize("marker", [b"%%EOF", b"%%EOF\n%%EOF"])
def test_eof_inside_a_stream_is_not_a_revision(marker: bytes) -> None:
    data = text_pdf(b"BT /F1 12 Tf 72 720 Td (" + marker.replace(b"\n", b" ") + b") Tj ET")
    assert len(extract_pdf_revision_ends(data)) == 1


def _raw_pdf(title: bytes) -> bytes:
    """A hand-written one-page PDF whose Info /Title is the given raw string bytes."""
    content = b"BT /F1 12 Tf 72 720 Td (INVOICE TOTAL 120.00) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Title (" + title + b") >>",
    ]
    out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R /Info 6 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


def test_stream_keyword_inside_a_string_cannot_hide_an_edited_revision() -> None:
    # Audit 2026-12-08 (fraud F1): `>>\nstream\n` inside a literal string made the byte scanner
    # swallow revision 0's %%EOF, so a changed amount passed as auto_pass.
    edit = b"q 1 1 1 rg 150 712 80 20 re f Q BT /F1 12 Tf 300 720 Td (9999.00) Tj ET"
    data = append_text(_raw_pdf(b"x >>\nstream\ny"), edit)
    ends = extract_pdf_revision_ends(data)
    assert len(ends) == 2
    codes = {f.code for f in analyze_pdf_revisions(data, ends, max_pages=10)}
    assert "PDF_REVISION_AMOUNT_ALTERED" in codes


def test_padding_a_page_past_the_object_cap_sends_it_to_review() -> None:
    # Audit 2026-12-08 (fraud F3): 5,000 tiny paths before a whiteout used to stop the visual
    # check silently, and the document auto-passed.
    pad = b"".join(b"0 0 0 RG 1 1 m 1 1 l S " for _ in range(5000))
    data = text_pdf(
        b"BT /F1 12 Tf 72 720 Td (INVOICE TOTAL 120.00) Tj ET "
        + pad
        + b" q 1 1 1 rg 150 712 80 20 re f Q"
    )
    codes = [f.code for f in analyze_pdf_visual(data, max_pages=10)]
    assert "INCOMPLETE_PAGE_COVERAGE" in codes
    assert "INCOMPLETE_PAGE_COVERAGE" in NOT_INSPECTED
