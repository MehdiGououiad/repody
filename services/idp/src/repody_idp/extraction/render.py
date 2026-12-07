"""Page images for the VLM, as OpenAI ``image_url`` content parts (base64 PNG data URLs).

PDF pages are rendered with PDFium (``pypdfium2``); Pillow decodes and encodes images. The same
decoders tell what an upload is (``inspect``): a file is a PDF or an image only if they can open
it, whatever its declared MIME type.

PDFium is not thread-safe, so every PDFium C call holds ``_PDFIUM`` — and releases it BEFORE
CPU-heavy PNG compression and base64 encoding so concurrent worker threads never stall behind
PNG encoding.
"""

import base64
import io
import math
import threading
from contextlib import closing
from dataclasses import dataclass
from typing import Any, BinaryIO

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image, ImageOps

PDF_DPI = 170  # NuExtract3's documented rendering resolution
MIN_MODEL_PIXELS = 3_000_000
MAX_RENDER_PIXELS = 4096 * 4096
MAX_RENDER_DIM = 8192
# Pillow refuses an image over twice this before decoding (image-bomb protection).
Image.MAX_IMAGE_PIXELS = 32_000_000
IMAGE_FORMATS = ("PNG", "JPEG", "WEBP")
PDF = "application/pdf"
_RENDER_CHUNK_PAGES = 4

_PDFIUM = threading.Lock()


class LockedPdfError(ValueError):
    """A PDF that needs a password to open: Repody cannot read it, and says so."""


@dataclass(frozen=True, slots=True)
class FileInfo:
    mime: str
    pages: int  # a PDF's pages, 1 for an image
    # Each page's pixels as the model gets it (see model_size), for its token count.
    page_pixels: tuple[int, ...] = ()


def _scale(width: float, height: float, dpi: int, min_pixels: int = 0) -> float:
    area = max(width * height, 1.0)
    max_dim = max(width, height, 1.0)
    desired = max(dpi / 72, (min_pixels / area) ** 0.5)
    return min(desired, (MAX_RENDER_PIXELS / area) ** 0.5, MAX_RENDER_DIM / max_dim)


def model_size(width: float, height: float, dpi: int = 72, area: float = 1.0) -> tuple[int, int]:
    """Pixel size a page of ``width`` x ``height`` is sent to the model at."""
    scale = _scale(width, height, dpi, MIN_MODEL_PIXELS) * area**0.5
    return max(1, round(width * scale)), max(1, round(height * scale))


def inspect(file: BinaryIO, *, max_pages: int | None = None) -> FileInfo | None:
    """Detect type, page count, and rendered page pixels from file headers (no full decode)."""
    try:
        file.seek(0)
        try:
            with Image.open(file, formats=IMAGE_FORMATS) as image:
                image.verify()
                width, height = model_size(image.width, image.height)
                return FileInfo(Image.MIME[image.format or ""], 1, (width * height,))
        except Image.DecompressionBombError:
            return None
        except (OSError, SyntaxError, KeyError):
            pass
        file.seek(0)
        try:
            with _PDFIUM, closing(pdfium.PdfDocument(file)) as pdf:
                total = len(pdf)
                limit = total if max_pages is None else min(total, max(0, max_pages))
                sizes = [pdf.get_page_size(index) for index in range(limit)]
            pixels = tuple(math.prod(model_size(w, h, PDF_DPI)) for w, h in sizes)
            return FileInfo(PDF, total, pixels)
        except pdfium.PdfiumError as error:
            if getattr(error, "err_code", None) == pdfium_c.FPDF_ERR_PASSWORD:
                raise LockedPdfError("The PDF requires a password to open.") from error
            return None
    finally:
        file.seek(0)


def _render_page_pil(page: pdfium.PdfPage, area: float) -> Image.Image:
    width, height = page.get_size()
    scale = _scale(width, height, PDF_DPI, MIN_MODEL_PIXELS) * area**0.5
    with closing(page.render(scale=scale)) as bitmap:  # pyright: ignore[reportArgumentType]
        return bitmap.to_pil().convert("RGB")


def _render_chunk(
    data: bytes, start: int, end: int, *, area: float
) -> tuple[int, list[Image.Image]]:
    """Render a small slice of PDF pages to PIL under ``_PDFIUM``, then release the lock."""
    images: list[Image.Image] = []
    with _PDFIUM, closing(pdfium.PdfDocument(data)) as pdf:
        total = len(pdf)
        stop = min(total, end)
        for index in range(start, stop):
            with closing(pdf[index]) as page:
                images.append(_render_page_pil(page, area))
    return total, images


def pdf_page_parts(
    data: bytes, *, max_pages: int | None, area: float = 1.0
) -> tuple[list[dict[str, Any]], int]:
    """Render PDF pages in bounded chunks, releasing ``_PDFIUM`` before PNG encoding."""
    with _PDFIUM, closing(pdfium.PdfDocument(data)) as pdf:
        total = len(pdf)
    count = min(total, max_pages or total)
    parts: list[dict[str, Any]] = []
    for start in range(0, count, _RENDER_CHUNK_PAGES):
        _, chunk_images = _render_chunk(
            data, start, min(count, start + _RENDER_CHUNK_PAGES), area=area
        )
        for img in chunk_images:
            with img:
                parts.append(image_part(img))
    return parts, total


def open_image(data: bytes) -> Image.Image:
    """Decode an uploaded image upright by EXIF orientation with transparency composited on white."""
    with Image.open(io.BytesIO(data)) as image:
        scale = (MAX_RENDER_PIXELS / max(1, image.width * image.height)) ** 0.5
        if scale < 1:
            image.thumbnail((max(1, int(image.width * scale)), max(1, int(image.height * scale))))
        upright = ImageOps.exif_transpose(image)
        if upright.mode in ("RGBA", "LA") or "transparency" in upright.info:
            rgba = upright.convert("RGBA")
            page = Image.new("RGB", rgba.size, "white")
            page.paste(rgba, mask=rgba.getchannel("A"))
            return page
        return upright.convert("RGB")


def model_image(image: Image.Image, area: float = 1.0) -> Image.Image:
    """Resize an upright image to ``model_size`` (bicubic, matching NuExtract3's processor)."""
    size = model_size(image.width, image.height, area=area)
    return image if size == image.size else image.resize(size, Image.Resampling.BICUBIC)


def image_part(image: Image.Image) -> dict[str, Any]:
    """Encode a Pillow image as an OpenAI PNG ``image_url`` data URL."""
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    url = f"data:image/png;base64,{base64.b64encode(buffer.getvalue()).decode()}"
    return {"type": "image_url", "image_url": {"url": url}}
