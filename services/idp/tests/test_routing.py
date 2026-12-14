"""Page routing: visible text, scans, hidden text layers, and PDFs pdf-inspector refuses."""

import io
import zlib
from typing import Any

import pytest
from PIL import Image

from repody_common.document_templates import DocumentDef
from repody_idp.extraction import client as inference_client
from repody_idp.extraction import pipeline, render, routing
from repody_idp.extraction.routing import PageRoute

VISIBLE, HIDDEN = 0, 3  # PDF text render modes


def _pdf(*pages: tuple[int | None, bool]) -> bytes:
    """A PDF with one page per (text render mode or None, covered by a full-page image)."""
    count = len(pages)
    kids = " ".join(f"{4 + 2 * index} 0 R" for index in range(count))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {count} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    image = 4 + 2 * count
    for index, (mode, scanned) in enumerate(pages):
        content = "q 595 0 0 842 0 0 cm /Im Do Q\n" if scanned else ""
        if mode is not None:
            lines = "".join(f"(Ligne {n} Prestation 1 418,90 EUR) Tj T*\n" for n in range(30))
            content += f"BT /F 12 Tf 20 TL {mode} Tr 50 800 Td\n{lines}ET"
        objects += [
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {5 + 2 * index} 0 R"
                f" /Resources << /Font << /F 3 0 R >> /XObject << /Im {image} 0 R >> >> >>"
            ).encode(),
            f"<< /Length {len(content)} >>\nstream\n{content}\nendstream".encode(),
        ]
    pixels = zlib.compress(b"\x80" * (1240 * 1754))  # A4 at 150 DPI
    objects.append(
        b"<< /Type /XObject /Subtype /Image /Width 1240 /Height 1754 /ColorSpace /DeviceGray"
        b" /BitsPerComponent 8 /Filter /FlateDecode /Length %d >>\nstream\n%b\nendstream"
        % (len(pixels), pixels)
    )
    out = io.BytesIO(b"%PDF-1.7\n")
    out.seek(0, io.SEEK_END)
    offsets: list[int] = []
    for number, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n%b\nendobj\n" % (number, body))
    xref = out.tell()
    size = len(objects) + 1
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % size)
    out.writelines(b"%010d 00000 n \n" % offset for offset in offsets)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (size, xref))
    return out.getvalue()


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (300, 400), "white").save(out, format="PNG")
    return out.getvalue()


def test_each_page_is_routed_on_its_own() -> None:
    data = _pdf((VISIBLE, False), (None, True), (HIDDEN, True))
    assert routing.page_routes(data, render.PDF, 3) == (
        PageRoute(0, has_text=True),
        PageRoute(1, has_text=False, reason="scanned"),
        PageRoute(2, has_text=False, reason="invisible_text_layer"),
    )


def test_one_scan_deep_in_a_long_pdf_is_found() -> None:
    pages = [(VISIBLE, False)] * 40
    data = _pdf(*pages[:17], (None, True), *pages[18:])
    routes = routing.page_routes(data, render.PDF, 40)
    assert [route.page for route in routes if not route.has_text] == [17]


def test_only_the_pages_sent_are_routed() -> None:
    data = _pdf(*[(VISIBLE, False)] * 4)
    assert [route.page for route in routing.page_routes(data, render.PDF, 2)] == [0, 1]


def test_an_image_file_is_one_page_without_text() -> None:
    assert routing.page_routes(_png(), "image/png", 1) == (
        PageRoute(0, has_text=False, reason=routing.IMAGE_FILE),
    )


async def test_a_pdf_the_inspector_refuses_is_still_extracted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise ValueError("Invalid PDF structure")

    async def fake_chat(_request: dict[str, Any]) -> inference_client.Reply:
        return inference_client.Reply(text="# ok", truncated=False)

    monkeypatch.setattr(routing.pdf_inspector, "extract_pages_markdown_bytes", refuse)
    monkeypatch.setattr(inference_client, "chat", fake_chat)
    data = _pdf((VISIBLE, False), (VISIBLE, False))

    assert {route.reason for route in routing.page_routes(data, render.PDF, 2)} == {
        routing.INSPECTION_FAILED
    }
    doc = DocumentDef(id="md", document_type="Doc", markdown_extraction=True)
    _, meta = await pipeline.extract(doc, data)
    assert meta.markdown_text == "# ok"
    assert meta.pages_sent == 2
