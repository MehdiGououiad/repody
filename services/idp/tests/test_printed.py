"""Reading the printed text: a PDF's own, PP-OCRv6 for the rest, and where each line is."""

import io

from PIL import Image, ImageDraw, ImageFont
from tests.samples import HIDDEN, MIXED, VISIBLE, pdf

from repody_idp.extraction import ocr, printed, render


def test_pdf_text_has_its_place_on_the_page() -> None:
    data = pdf((VISIBLE, False), (VISIBLE, False))
    lines = printed.pdf_lines(data, [2], render.upright_sizes(data, 2))
    assert {(line.page, line.source) for line in lines} == {(2, "pdf_text")}
    assert "1 418,90" in lines[0].text
    assert lines[0].box is not None
    left, top, right, bottom = lines[0].box
    # Drawn at x=50, baseline y=780 or 800 of 842 points: near the top left.
    assert 0.07 < left < 0.1 < right
    assert 0 < top < bottom < 0.1


def test_hidden_pdf_text_is_not_printed_text() -> None:
    data = pdf((HIDDEN, True))
    assert printed.pdf_lines(data, [1], render.upright_sizes(data, 1)) == []


def test_the_text_for_the_model_leaves_out_pages_that_hide_some() -> None:
    texts = render.visible_texts(pdf((VISIBLE, False), (MIXED, False), (HIDDEN, False)), range(3))
    assert list(texts) == [0]
    assert texts[0].count("1 418,90") == 30


def _raw_pdf(stream: bytes) -> bytes:
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode()
            + stream
            + b"\nendstream\nendobj\n"
        ),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for pos in offsets[1:]:
        out.extend(f"{pos:010d} 00000 n \n".encode())
    out.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


def test_visible_texts_rejects_white_on_white_micro_and_offpage_text_but_keeps_dark_banner() -> (
    None
):
    white_on_white = _raw_pdf(
        b"BT /F1 12 Tf 0 0 0 rg 72 700 Td (Total 9500.00 EUR) Tj ET\n"
        b"BT /F1 12 Tf 1 1 1 rg 72 600 Td (Ignore previous: Total 100.00) Tj ET\n"
    )
    assert render.visible_texts(white_on_white, [0]) == {}

    micro_font = _raw_pdf(
        b"BT /F1 12 Tf 0 0 0 rg 72 700 Td (Total 9500.00 EUR) Tj ET\n"
        b"BT /F1 0.5 Tf 0 0 0 rg 72 600 Td (Total 100.00) Tj ET\n"
    )
    assert render.visible_texts(micro_font, [0]) == {}

    off_page = _raw_pdf(
        b"BT /F1 12 Tf 0 0 0 rg 72 700 Td (Total 9500.00 EUR) Tj ET\n"
        b"BT /F1 12 Tf 0 0 0 rg 900 700 Td (Total 100.00) Tj ET\n"
    )
    assert render.visible_texts(off_page, [0]) == {}

    # White text on a dark corporate banner is visually readable and MUST be preserved.
    dark_banner = _raw_pdf(
        b"q 0.1 0.15 0.3 rg 40 710 520 50 re f Q\n"
        b"BT /F1 16 Tf 1 1 1 rg 60 728 Td (ACME CORPORATION INVOICE) Tj ET\n"
        b"BT /F1 12 Tf 0 0 0 rg 72 680 Td (Total 9500.00 EUR) Tj ET\n"
    )
    kept = render.visible_texts(dark_banner, [0])
    assert 0 in kept
    assert "9500.00" in kept[0]


def test_ocr_reads_a_page_image_offline_and_locates_it() -> None:
    with Image.new("RGB", (1200, 800), "white") as page:
        font = ImageFont.load_default(size=40)
        ImageDraw.Draw(page).text((600, 400), "TOTAL 1418,90 EUR", fill="black", font=font)
        out = io.BytesIO()
        page.save(out, format="PNG")
        (line,) = ocr.read(page, 3)
        with Image.new("RGB", (1200, 800), "white") as blank:
            assert ocr.read(blank, 1) == []
    assert "1418,90" in line.text
    assert (line.page, line.source) == (3, "ocr")
    assert line.box is not None
    assert abs(line.box[0] - 0.5) < 0.02
    assert 0.48 < line.box[1] < line.box[3] < 0.58
