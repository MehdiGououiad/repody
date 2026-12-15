"""Which pages of a document carry visible text, and which are only a picture of it.

pdf-inspector (https://github.com/firecrawl/pdf-inspector/blob/main/docs/python.md) decides page by
page. Its faster ``classify_pdf`` and ``detect_pdf`` sample eight pages, so they miss one scanned
page in a long PDF.

A route is a fact about the page, not a promise about its text: a page with visible text can still
have fonts that decode to the wrong characters. So OCR reads those pages too (``verify``).
"""

from dataclasses import dataclass

import pdf_inspector
import structlog

from repody_idp.extraction import render

log = structlog.get_logger(__name__)

IMAGE_FILE = "image_file"
INSPECTION_FAILED = "inspection_failed"


@dataclass(frozen=True, slots=True)
class PageRoute:
    page: int  # from 0
    has_text: bool
    # Why the page has no usable text: pdf-inspector's identifier (``scanned``,
    # ``invisible_text_layer``...) or one of the above. None on a text page and on a blank one.
    reason: str | None = None


def page_routes(data: bytes, mime: str, pages: int) -> tuple[PageRoute, ...]:
    """Route the first ``pages`` pages of a document ``render.inspect`` has accepted.

    PDFium opens damaged PDFs that pdf-inspector refuses. Those are still readable as images, so a
    failed inspection routes every page as one instead of failing the document.
    """
    if mime != render.PDF:
        return (PageRoute(0, has_text=False, reason=IMAGE_FILE),)
    try:
        result = pdf_inspector.extract_pages_markdown_bytes(data, pages=list(range(pages)))
    except Exception:
        log.warning("page_routing_failed", exc_info=True)
        return tuple(
            PageRoute(page, has_text=False, reason=INSPECTION_FAILED) for page in range(pages)
        )
    return tuple(
        PageRoute(page.page, has_text=not page.needs_ocr, reason=page.ocr_reason)
        for page in result.pages
    )
