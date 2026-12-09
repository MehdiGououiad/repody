"""Load an uploaded document: its type, page count, revisions and the reviewer's page previews."""

from __future__ import annotations

import ctypes
import io
import math
import re
from contextlib import closing
from dataclasses import dataclass, field
from threading import Lock
from typing import Any

import pikepdf
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
import structlog
from PIL import Image, ImageOps
from pyhanko.pdf_utils.reader import PdfFileReader

from repody_common.contracts import ArtifactRef
from repody_fraud.detectors.intake import MAX_IMAGE_PIXELS, MAX_PDF_PAGES, file_type
from repody_fraud.schemas.analyses import GeneratedEvidence

log = structlog.get_logger(__name__)

PDFIUM_LOCK = Lock()  # PDFium is not thread-safe.
_PREVIEW_DPI = 110
_PREVIEW_PAGE_PIXELS = 4_000_000
_PREVIEW_TOTAL_PIXELS = 24_000_000
_WEBP_QUALITY = 80
_STARTXREF_EOF_RE = re.compile(rb"startxref\s+(\d+)\s*%%EOF(?:\r\n|\r|\n)?")


BBox = tuple[float, float, float, float]


def _fraction(value: float, limit: float) -> float:
    return round(min(1.0, max(0.0, value / limit)), 4) if limit > 0 else 0.0


def norm_bbox(bounds: BBox, width: float, height: float) -> BBox:
    """PDF bounds (left, bottom, right, top) as fractions of the page, from its top-left corner."""
    left, bottom, right, top = bounds
    return (
        _fraction(left, width),
        _fraction(height - top, height),
        _fraction(right, width),
        _fraction(height - bottom, height),
    )


def text_object_text(obj: Any, textpage: pdfium.PdfTextPage) -> str:
    """The text a PDFium text object draws (``FPDFTextObj_GetText``: UTF-16LE ending in NUL)."""
    nbytes = int(pdfium_c.FPDFTextObj_GetText(obj, textpage, None, 0))
    if nbytes <= 2:
        return ""
    buf = ctypes.create_string_buffer(nbytes)
    pdfium_c.FPDFTextObj_GetText(
        obj, textpage, ctypes.cast(buf, ctypes.POINTER(ctypes.c_ushort)), nbytes
    )
    return buf.raw[: nbytes - 2].decode("utf-16-le", errors="replace").strip()


class PageLimitExceededError(ValueError):
    """Raised when PDFium reports more pages than the intake safety cap."""

    def __init__(self, total_pages: int, max_pages: int) -> None:
        super().__init__(
            f"The PDF has {total_pages} pages; files over {max_pages} pages are not inspected."
        )
        self.total_pages = total_pages
        self.max_pages = max_pages


@dataclass(frozen=True, slots=True)
class Document:
    """One source file, read once: what the detectors and the reviewer need from it."""

    artifact: ArtifactRef
    raw_bytes: bytes
    is_pdf: bool
    page_count: int
    previews: list[GeneratedEvidence] = field(default_factory=list)
    revision_ends: list[int] = field(default_factory=list)


def _webp(image: Image.Image) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format="WEBP", quality=_WEBP_QUALITY, method=4)
    return buf.getvalue()


def _preview(image: Image.Image, page: int) -> GeneratedEvidence:
    return GeneratedEvidence(
        kind="page_preview",
        mime_type="image/webp",
        data=_webp(image),
        file_name=f"page-preview-p{page}.webp",
    )


def _fit_scale(width: float, height: float, scale: float, pixels: int) -> float:
    if not all(math.isfinite(value) and value > 0 for value in (width, height, scale)):
        raise ValueError("Invalid PDF page dimensions.")
    scale = min(scale, math.sqrt(pixels / width / height))
    while math.ceil(width * scale) * math.ceil(height * scale) > pixels:  # PDFium rounds up
        scale *= 0.99
    return scale


def _pdf_previews(
    data: bytes, *, max_pages: int, max_total_pages: int = MAX_PDF_PAGES
) -> tuple[int, list[GeneratedEvidence]]:
    previews: list[GeneratedEvidence] = []
    remaining = _PREVIEW_TOTAL_PIXELS
    with PDFIUM_LOCK, closing(pdfium.PdfDocument(data)) as doc:
        total = len(doc)
        if total > max_total_pages:
            raise PageLimitExceededError(total, max_total_pages)
        for index in range(min(total, max_pages)):
            with closing(doc[index]) as page:
                width, height = page.get_size()
                pixels = min(_PREVIEW_PAGE_PIXELS, remaining)
                if pixels <= 0:
                    break
                scale = _fit_scale(width, height, _PREVIEW_DPI / 72.0, pixels)
                with (
                    closing(page.render(scale=scale)) as bitmap,  # pyright: ignore[reportArgumentType]
                    bitmap.to_pil().convert("RGB") as image,
                ):
                    previews.append(_preview(image, index + 1))
                    remaining -= image.width * image.height
    return total, previews


def _image_preview(data: bytes) -> GeneratedEvidence:
    try:
        with Image.open(io.BytesIO(data)) as img:
            width, height = img.size
            if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
                raise ValueError("The image is empty or too large to inspect.")
            if width * height > _PREVIEW_PAGE_PIXELS:
                ratio = math.sqrt(_PREVIEW_PAGE_PIXELS / (width * height))
                size = (max(1, int(width * ratio)), max(1, int(height * ratio)))
                img.draft("RGB", size)  # JPEG decodes at a lower scale: no full-size bitmap
                upright = ImageOps.exif_transpose(img)
                rgb = upright.convert("RGB").resize(size, Image.Resampling.LANCZOS)
            else:
                upright = ImageOps.exif_transpose(img)
                rgb = upright.convert("RGB")
            with rgb:
                return _preview(rgb, 1)
    except Image.DecompressionBombError as exc:
        raise ValueError("The image is too large to inspect.") from exc
    except (OSError, SyntaxError) as exc:  # Pillow's errors for a truncated or unknown image
        raise ValueError("The image can't be read.") from exc


def _is_truly_linearized(data: bytes) -> bool:
    """Verify linearization via pikepdf's structural parser rather than raw byte scanning."""
    try:
        with pikepdf.open(io.BytesIO(data)) as pdf:
            return bool(pdf.is_linearized)
    except pikepdf.PdfError:
        return False


def _revision_end(data: bytes, startxref: int, search_from: int) -> int | None:
    """Offset just past the ``startxref <startxref> %%EOF`` that closes one revision."""
    for match in _STARTXREF_EOF_RE.finditer(data, search_from):
        if int(match.group(1)) == startxref:
            return match.end()
    return None


def extract_pdf_revision_ends(data: bytes, *, is_linearized: bool | None = None) -> list[int]:
    """Offsets just past each ``%%EOF`` that ends a revision, from the parsed xref sections.

    pyHanko follows the ``/Prev`` chain of every incremental save, so bytes that only look like
    PDF syntax (``stream`` or ``%%EOF`` inside a string) cannot hide or invent a revision.
    """
    if not data.lstrip().startswith(b"%PDF-"):
        return []
    try:
        xrefs = PdfFileReader(io.BytesIO(data), strict=False).xrefs
        sections = [xrefs.get_xref_container_info(rev) for rev in range(xrefs.total_revisions)]
    except Exception as exc:  # a broken xref chain means no revisions to report
        log.info("pdf_revisions_unreadable", exc_info=exc)
        return []
    found = (
        _revision_end(data, section.declared_startxref, section.end_location)
        for section in sections
    )
    ends = sorted({end for end in found if end is not None})
    # A genuinely linearized ("Fast Web View") file ends its first-page section with its own %%EOF:
    # verify structurally via pikepdf so a spoofed "% /Linearized" comment cannot drop revision 0.
    if len(ends) > 1:
        linearized = _is_truly_linearized(data) if is_linearized is None else is_linearized
        if linearized:
            ends = ends[1:]
    return ends


def load_document(
    artifact: ArtifactRef,
    data: bytes,
    *,
    max_pages: int,
    max_total_pages: int = MAX_PDF_PAGES,
    is_linearized: bool | None = None,
) -> Document:
    """Read a PDF or an image once. Raises ``ValueError`` for a file that can't be read."""
    if not data:
        raise ValueError("The document is empty.")
    if file_type(data) == "pdf":  # the bytes decide, not the declared MIME type
        try:
            page_count, previews = _pdf_previews(
                data, max_pages=max_pages, max_total_pages=max_total_pages
            )
        except pdfium.PdfiumError as exc:
            raise ValueError("The PDF can't be opened.") from exc
        return Document(
            artifact=artifact,
            raw_bytes=data,
            is_pdf=True,
            page_count=page_count,
            previews=previews,
            revision_ends=extract_pdf_revision_ends(data, is_linearized=is_linearized),
        )
    return Document(
        artifact=artifact,
        raw_bytes=data,
        is_pdf=False,
        page_count=1,
        previews=[_image_preview(data)],
    )
