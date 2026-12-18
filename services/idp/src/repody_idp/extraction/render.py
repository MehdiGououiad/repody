"""Page images for the VLM, as OpenAI ``image_url`` content parts (base64 PNG data URLs).

PDF pages are rendered with PDFium (``pypdfium2``); Pillow decodes and encodes images. The same
decoders tell what an upload is (``inspect``): a file is a PDF or an image only if they can open
it, whatever its declared MIME type.

PDFium is not thread-safe, so every PDFium C call holds ``_PDFIUM`` — and releases it BEFORE
CPU-heavy PNG compression and base64 encoding so concurrent worker threads never stall behind
PNG encoding.
"""

import base64
import ctypes
import io
import math
import threading
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import CancelledError
from contextlib import closing
from dataclasses import dataclass
from typing import Any, BinaryIO

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image, ImageChops, ImageOps, ImageStat

from repody_idp.extraction.errors import UnreadableDocumentError

PDF_DPI = 170  # NuExtract3's documented rendering resolution
MIN_MODEL_PIXELS = 3_000_000
MAX_RENDER_PIXELS = 4096 * 4096
MAX_RENDER_DIM = 8192
# Pillow refuses an image over twice this before decoding (image-bomb protection).
Image.MAX_IMAGE_PIXELS = 32_000_000
IMAGE_FORMATS = ("PNG", "JPEG", "WEBP")
PDF = "application/pdf"
# Four Hatchet slots retain at most 96 MiB of image URLs.
MAX_ENCODED_BYTES = 24 * 1024 * 1024
_PNG_PREFIX = "data:image/png;base64,"

_TURNS = {
    90: Image.Transpose.ROTATE_90,
    180: Image.Transpose.ROTATE_180,
    270: Image.Transpose.ROTATE_270,
}

_PDFIUM = threading.Lock()
# Text render modes that paint no glyph: the words of a hidden layer.
_UNSEEN = (pdfium_c.FPDF_TEXTRENDERMODE_INVISIBLE, pdfium_c.FPDF_TEXTRENDERMODE_CLIP)
_STROKE_ONLY = (pdfium_c.FPDF_TEXTRENDERMODE_STROKE, pdfium_c.FPDF_TEXTRENDERMODE_STROKE_CLIP)
_MIN_VISIBLE_ALPHA = 16
_NEAR_WHITE_CHANNEL = 245
_MIN_VISIBLE_FONT_PT = 1.5
_HIDDEN_VERIFY_SCALE = 1.5
_MIN_VISIBLE_STDDEV = 12.0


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


def model_size(width: float, height: float, dpi: int = 72) -> tuple[int, int]:
    """Pixel size a page of ``width`` x ``height`` is sent to the model at."""
    scale = _scale(width, height, dpi, MIN_MODEL_PIXELS)
    return max(1, round(width * scale)), max(1, round(height * scale))


def inspect(file: BinaryIO, *, max_pages: int) -> FileInfo | None:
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
                sizes = [pdf.get_page_size(index) for index in range(min(total, max_pages))]
            pixels = tuple(math.prod(model_size(w, h, PDF_DPI)) for w, h in sizes)
            return FileInfo(PDF, total, pixels)
        except pdfium.PdfiumError as error:
            if error.err_code == pdfium_c.FPDF_ERR_PASSWORD:
                raise LockedPdfError("The PDF requires a password to open.") from error
            return None
    finally:
        file.seek(0)


def turned(image: Image.Image, degrees: int) -> Image.Image:
    """``image`` turned counter-clockwise by a multiple of 90 degrees."""
    return image.transpose(_TURNS[degrees]) if degrees else image


def page_images(
    data: bytes,
    mime: str,
    pages: Sequence[int],
    *,
    turns: Mapping[int, int] | None = None,
    stopped: threading.Event | None = None,
) -> Iterator[Image.Image]:
    """The pages (from 0) as the model sees them, decoded one at a time: close each after use.

    ``turns``: the degrees, counter-clockwise, to turn each page that is not upright.

    ``stopped`` ends the work between two pages when its caller was cancelled.
    """
    turns = turns or {}
    if mime != PDF:
        with open_image(data) as image:
            yield turned(model_image(image), turns.get(0, 0))
        return
    with _PDFIUM:
        pdf = pdfium.PdfDocument(data)
    try:
        for index in pages:
            if stopped is not None and stopped.is_set():
                raise CancelledError
            with _PDFIUM, closing(pdf[index]) as page:
                width, height = page.get_size()
                scale = _scale(width, height, PDF_DPI, MIN_MODEL_PIXELS)
                with closing(page.render(scale=scale)) as bitmap:  # pyright: ignore[reportArgumentType]
                    image = bitmap.to_pil().convert("RGB")
            yield turned(image, turns.get(index, 0))
    finally:
        with _PDFIUM:
            pdf.close()


def _text_fill_rgba(obj: Any) -> tuple[int, int, int, int] | None:
    r, g, b, a = ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint()
    ok = pdfium_c.FPDFPageObj_GetFillColor(
        obj, ctypes.byref(r), ctypes.byref(g), ctypes.byref(b), ctypes.byref(a)
    )
    return (int(r.value), int(g.value), int(b.value), int(a.value)) if ok else None


def _text_font_size(obj: Any) -> float | None:
    size = ctypes.c_float()
    return float(size.value) if pdfium_c.FPDFTextObj_GetFontSize(obj, ctypes.byref(size)) else None


def _has_visible_contrast(
    gray: Image.Image, bounds: tuple[float, float, float, float], page_height: float
) -> bool:
    x0 = max(0, min(gray.width - 1, int(bounds[0] * _HIDDEN_VERIFY_SCALE)))
    x1 = max(x0 + 1, min(gray.width, int(bounds[2] * _HIDDEN_VERIFY_SCALE)))
    y0 = max(0, min(gray.height - 1, int((page_height - bounds[3]) * _HIDDEN_VERIFY_SCALE)))
    y1 = max(y0 + 1, min(gray.height, int((page_height - bounds[1]) * _HIDDEN_VERIFY_SCALE)))
    return float(ImageStat.Stat(gray.crop((x0, y0, x1, y1))).stddev[0]) >= _MIN_VISIBLE_STDDEV


def _page_hides_text(page: pdfium.PdfPage) -> bool:
    """True when any text object on ``page`` is invisible, transparent, micro-font, off-page,
    or white-on-white."""
    width, height = page.get_size()
    near_white_bounds: list[tuple[float, float, float, float]] = []
    for obj in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_TEXT]):
        mode = int(pdfium_c.FPDFTextObj_GetTextRenderMode(obj))
        if mode in _UNSEEN:
            return True
        size = _text_font_size(obj)
        try:
            left, bottom, right, top = obj.get_bounds()
        except pdfium.PdfiumError:
            continue
        if (size is not None and size < _MIN_VISIBLE_FONT_PT) and (
            top - bottom
        ) < _MIN_VISIBLE_FONT_PT:
            return True
        if right <= 0.0 or left >= width or top <= 0.0 or bottom >= height:
            return True
        if mode not in _STROKE_ONLY and (rgba := _text_fill_rgba(obj)) is not None:
            r, g, b, a = rgba
            if a < _MIN_VISIBLE_ALPHA:
                return True
            if r >= _NEAR_WHITE_CHANNEL and g >= _NEAR_WHITE_CHANNEL and b >= _NEAR_WHITE_CHANNEL:
                near_white_bounds.append((left, bottom, right, top))
    if not near_white_bounds:
        return False
    with closing(page.render(scale=_HIDDEN_VERIFY_SCALE)) as bitmap:  # pyright: ignore[reportArgumentType]
        gray = bitmap.to_pil().convert("L")
    try:
        return any(not _has_visible_contrast(gray, box, height) for box in near_white_bounds)
    finally:
        gray.close()


def visible_texts(data: bytes, pages: Sequence[int]) -> dict[int, str]:
    """The text of each of ``pages`` (from 0), leaving out every page that also hides some."""
    texts: dict[int, str] = {}
    with _PDFIUM, closing(pdfium.PdfDocument(data)) as pdf:
        for index in pages:
            with closing(pdf[index]) as page:
                if _page_hides_text(page):
                    continue
                with closing(page.get_textpage()) as text:
                    texts[index] = text.get_text_bounded()
    return texts


def upright_sizes(data: bytes, pages: int) -> dict[int, tuple[float, float]]:
    """Width and height in points of the first ``pages`` PDF pages (from 1) shown as drawn."""
    with _PDFIUM, closing(pdfium.PdfDocument(data)) as pdf:
        return {
            index + 1: page.get_size()
            for index in range(pages)
            if not (page := pdf[index]).get_rotation()
        }


def open_image(data: bytes) -> Image.Image:
    """Decode an uploaded image upright by EXIF orientation with transparency composited on white."""
    with Image.open(io.BytesIO(data), formats=IMAGE_FORMATS) as image:
        scale = min(
            (MAX_RENDER_PIXELS / max(1, image.width * image.height)) ** 0.5,
            MAX_RENDER_DIM / max(1, image.width, image.height),
        )
        if scale < 1:
            image.thumbnail((max(1, int(image.width * scale)), max(1, int(image.height * scale))))
        upright = ImageOps.exif_transpose(image)
        if upright.mode in ("RGBA", "LA") or "transparency" in upright.info:
            rgba = upright.convert("RGBA")
            page = Image.new("RGB", rgba.size, "white")
            page.paste(rgba, mask=rgba.getchannel("A"))
            return page
        return upright.convert("RGB")


def model_image(image: Image.Image) -> Image.Image:
    """Resize an upright image to ``model_size`` (bicubic, matching NuExtract3's processor)."""
    size = model_size(image.width, image.height)
    return image if size == image.size else image.resize(size, Image.Resampling.BICUBIC)


def _save_png(image: Image.Image, buffer: io.BytesIO) -> None:
    # A single channel is lossless only when every RGB pixel is neutral, including annotations.
    if image.mode == "RGB":
        with closing(image.getchannel("R")) as red:
            if all(
                ImageChops.difference(red, image.getchannel(band)).getbbox() is None
                for band in ("G", "B")
            ):
                red.save(buffer, format="PNG")
                return
    image.save(buffer, format="PNG", compress_level=1)


def image_part(image: Image.Image, *, remaining: int = MAX_ENCODED_BYTES) -> dict[str, Any]:
    """Encode a Pillow image as an OpenAI PNG ``image_url`` data URL."""
    buffer = io.BytesIO()
    _save_png(image, buffer)
    # Base64 represents every three bytes as four ASCII characters, including padding.
    if len(_PNG_PREFIX) + 4 * ((buffer.tell() + 2) // 3) > remaining:
        raise UnreadableDocumentError(
            "Rendered images exceed the 24 MiB model request image limit."
        )
    url = _PNG_PREFIX + base64.b64encode(buffer.getbuffer()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": url}}
