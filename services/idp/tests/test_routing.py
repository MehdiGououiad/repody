"""Page routing: visible text, scans, hidden text layers, and PDFs pdf-inspector refuses."""

import io
from typing import Any

import pytest
from PIL import Image
from tests.samples import HIDDEN, VISIBLE, pdf

from repody_common.document_templates import DocumentDef
from repody_idp.extraction import client as inference_client
from repody_idp.extraction import pipeline, render, routing
from repody_idp.extraction.routing import PageRoute


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (300, 400), "white").save(out, format="PNG")
    return out.getvalue()


def test_each_page_is_routed_on_its_own() -> None:
    data = pdf((VISIBLE, False), (None, True), (HIDDEN, True))
    assert routing.page_routes(data, render.PDF, 3) == (
        PageRoute(0, has_text=True),
        PageRoute(1, has_text=False, reason="scanned"),
        PageRoute(2, has_text=False, reason="invisible_text_layer"),
    )


def test_one_scan_deep_in_a_long_pdf_is_found() -> None:
    pages = [(VISIBLE, False)] * 40
    data = pdf(*pages[:17], (None, True), *pages[18:])
    routes = routing.page_routes(data, render.PDF, 40)
    assert [route.page for route in routes if not route.has_text] == [17]


def test_only_the_pages_sent_are_routed() -> None:
    data = pdf(*[(VISIBLE, False)] * 4)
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
    data = pdf((VISIBLE, False), (VISIBLE, False))

    assert {route.reason for route in routing.page_routes(data, render.PDF, 2)} == {
        routing.INSPECTION_FAILED
    }
    doc = DocumentDef(id="md", document_type="Doc", markdown_extraction=True)
    meta = (await pipeline.extract(doc, data)).meta
    assert meta.markdown_text == "# ok"
    assert meta.pages_sent == 2
