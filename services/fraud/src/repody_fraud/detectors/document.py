"""Load an uploaded document: its type, page count, revisions and the reviewer's page previews."""

from __future__ import annotations

import hashlib
import io
import math
import re
from contextlib import closing
from dataclasses import dataclass, field
from threading import Lock

import pikepdf
import pypdfium2 as pdfium
from PIL import Image, ImageOps

from repody_common.contracts import ArtifactRef
from repody_fraud.detectors.intake import MAX_IMAGE_PIXELS, MAX_PDF_PAGES, file_type
from repody_fraud.schemas.analyses import GeneratedEvidence

PDFIUM_LOCK = Lock()  # PDFium is not thread-safe.
_PREVIEW_DPI = 110
_PREVIEW_PAGE_PIXELS = 4_000_000
_PREVIEW_TOTAL_PIXELS = 24_000_000
_WEBP_QUALITY = 80
_DIRECT_LENGTH_RE = re.compile(rb"/Length\s+(\d+)(?!\s+\d+\s+R\b)")
_STREAM_PRECEDING_BYTES = frozenset(b" \t\r\n\f\x00>")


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
    sha256: str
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


def _is_inside_pdf_comment(data: bytes, offset: int) -> bool:
    """Return True if ``offset`` lies on a PDF ``%`` comment line."""
    line_start = max(data.rfind(b"\n", 0, offset), data.rfind(b"\r", 0, offset)) + 1
    return b"%" in data[line_start:offset]


def _skip_stream(data: bytes, stream_at: int) -> int:
    after = stream_at + 6
    eol = 2 if data[after : after + 2] == b"\r\n" else 1 if data[after : after + 1] == b"\n" else 0
    preceded_ok = stream_at == 0 or data[stream_at - 1] in _STREAM_PRECEDING_BYTES
    if not preceded_ok or eol == 0 or _is_inside_pdf_comment(data, stream_at):
        return after
    # A valid PDF stream immediately follows a stream dictionary (`>>`).
    preceding = data[max(0, stream_at - 32) : stream_at].rstrip()
    if not preceding.endswith(b">>"):
        return after
    body = after + eol
    declared = list(_DIRECT_LENGTH_RE.finditer(data[max(0, stream_at - 256) : stream_at]))
    if declared:
        end = body + int(declared[-1].group(1))
        rel = data[end : end + 32].find(b"endstream") if end <= len(data) else -1
        if rel != -1:
            return end + rel + 9
    end_at = data.find(b"endstream", body)
    return end_at + 9 if end_at != -1 else body


def _is_truly_linearized(data: bytes) -> bool:
    """Verify linearization via pikepdf's structural parser rather than raw byte scanning."""
    try:
        with pikepdf.open(io.BytesIO(data)) as pdf:
            return bool(pdf.is_linearized)
    except pikepdf.PdfError:
        return False


def extract_pdf_revision_ends(data: bytes, *, is_linearized: bool | None = None) -> list[int]:
    """Offsets just past each ``%%EOF`` that ends a revision, ignoring any inside a stream."""
    if not data.lstrip().startswith(b"%PDF-"):
        return []
    ends: list[int] = []
    pos = 0
    while pos < len(data):
        eof_at = data.find(b"%%EOF", pos)
        if eof_at == -1:
            break
        stream_at = data.find(b"stream", pos)
        if stream_at != -1 and stream_at < eof_at:
            pos = _skip_stream(data, stream_at)
            continue
        end = eof_at + 5
        if data[end : end + 2] == b"\r\n":
            end += 2
        elif data[end : end + 1] in (b"\n", b"\r"):
            end += 1
        if (eof_at == 0 or data[eof_at - 1] in (10, 13)) and end > 32:
            ends.append(end)
        pos = end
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
    sha256 = artifact.sha256 or hashlib.sha256(data).hexdigest()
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
            sha256=sha256,
            page_count=page_count,
            previews=previews,
            revision_ends=extract_pdf_revision_ends(data, is_linearized=is_linearized),
        )
    return Document(
        artifact=artifact,
        raw_bytes=data,
        is_pdf=False,
        sha256=sha256,
        page_count=1,
        previews=[_image_preview(data)],
    )
