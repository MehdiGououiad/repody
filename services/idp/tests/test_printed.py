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
