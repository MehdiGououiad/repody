"""Load an uploaded document: its type, page count, revisions and the reviewer's page previews."""

from __future__ import annotations

import hashlib
import io
import math
import re
from contextlib import closing
from dataclasses import dataclass, field
from threading import Lock

import pypdfium2 as pdfium
from PIL import Image

from repody_common.contracts import ArtifactRef
from repody_fraud.detectors.intake import MAX_IMAGE_PIXELS, file_type
from repody_fraud.schemas.analyses import GeneratedEvidence

_PDFIUM_LOCK = Lock()  # PDFium is not thread-safe.
_PREVIEW_DPI = 110
_PREVIEW_PAGE_PIXELS = 4_000_000
_PREVIEW_TOTAL_PIXELS = 24_000_000
_DIRECT_LENGTH_RE = re.compile(rb"/Length\s+(\d+)(?!\s+\d+\s+R\b)")
_STREAM_PRECEDING_BYTES = frozenset(b" \t\r\n\f\x00>")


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


def _png(image: Image.Image) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def _preview(image: Image.Image, page: int) -> GeneratedEvidence:
    return GeneratedEvidence(
        kind="page_preview",
        mime_type="image/png",
        data=_png(image),
        file_name=f"page-preview-p{page}.png",
    )


def _fit_scale(width: float, height: float, scale: float, pixels: int) -> float:
    if not all(math.isfinite(value) and value > 0 for value in (width, height, scale)):
        raise ValueError("Invalid PDF page dimensions.")
    scale = min(scale, math.sqrt(pixels / width / height))
    while math.ceil(width * scale) * math.ceil(height * scale) > pixels:  # PDFium rounds up
        scale *= 0.99
    return scale


def _pdf_previews(data: bytes, *, max_pages: int) -> tuple[int, list[GeneratedEvidence]]:
    previews: list[GeneratedEvidence] = []
    remaining = _PREVIEW_TOTAL_PIXELS
    with _PDFIUM_LOCK, closing(pdfium.PdfDocument(data)) as doc:
        total = len(doc)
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
                rgb = img.convert("RGB").resize(size, Image.Resampling.LANCZOS)
            else:
                rgb = img.convert("RGB")
            with rgb:
                return _preview(rgb, 1)
    except Image.DecompressionBombError as exc:
        raise ValueError("The image is too large to inspect.") from exc
    except (OSError, SyntaxError) as exc:  # Pillow's errors for a truncated or unknown image
        raise ValueError("The image can't be read.") from exc


def _skip_stream(data: bytes, stream_at: int) -> int:
    after = stream_at + 6
    eol = 2 if data[after : after + 2] == b"\r\n" else 1 if data[after : after + 1] == b"\n" else 0
    preceded_ok = stream_at == 0 or data[stream_at - 1] in _STREAM_PRECEDING_BYTES
    if not preceded_ok or eol == 0:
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


def extract_pdf_revision_ends(data: bytes) -> list[int]:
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
    # A linearized ("Fast Web View") file ends its first-page section with its own %%EOF: that
    # section is part of the original file, not a revision. ISO 32000-1 annex F puts the
    # linearization dictionary in the first 1024 bytes.
    if len(ends) > 1 and b"/Linearized" in data[:1024]:
        ends = ends[1:]
    return ends


def load_document(artifact: ArtifactRef, data: bytes, *, max_pages: int) -> Document:
    """Read a PDF or an image once. Raises ``ValueError`` for a file that can't be read."""
    if not data:
        raise ValueError("The document is empty.")
    sha256 = hashlib.sha256(data).hexdigest()
    if file_type(data) == "pdf":  # the bytes decide, not the declared MIME type
        try:
            page_count, previews = _pdf_previews(data, max_pages=max_pages)
        except pdfium.PdfiumError as exc:
            raise ValueError("The PDF can't be opened.") from exc
        return Document(
            artifact=artifact,
            raw_bytes=data,
            is_pdf=True,
            sha256=sha256,
            page_count=page_count,
            previews=previews,
            revision_ends=extract_pdf_revision_ends(data),
        )
    return Document(
        artifact=artifact,
        raw_bytes=data,
        is_pdf=False,
        sha256=sha256,
        page_count=1,
        previews=[_image_preview(data)],
    )
