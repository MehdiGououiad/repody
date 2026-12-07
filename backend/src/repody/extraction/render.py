"""Legacy backend shim delegating page rendering to ``repody_idp.extraction.render``."""

import io
from contextlib import closing

import pypdfium2 as pdfium
from PIL import Image
from repody_idp.extraction.render import (
    _PDFIUM as _PDFIUM,
)
from repody_idp.extraction.render import (
    IMAGE_FORMATS as IMAGE_FORMATS,
)
from repody_idp.extraction.render import (
    MAX_RENDER_PIXELS as MAX_RENDER_PIXELS,
)
from repody_idp.extraction.render import (
    MIN_MODEL_PIXELS as MIN_MODEL_PIXELS,
)
from repody_idp.extraction.render import (
    PDF as PDF,
)
from repody_idp.extraction.render import (
    PDF_DPI as PDF_DPI,
)
from repody_idp.extraction.render import (
    FileInfo as FileInfo,
)
from repody_idp.extraction.render import (
    LockedPdfError as LockedPdfError,
)
from repody_idp.extraction.render import (
    _scale as _scale,
)
from repody_idp.extraction.render import (
    image_part as image_part,
)
from repody_idp.extraction.render import (
    inspect as inspect,
)
from repody_idp.extraction.render import (
    model_image as model_image,
)
from repody_idp.extraction.render import (
    model_size as model_size,
)
from repody_idp.extraction.render import (
    open_image as open_image,
)
from repody_idp.extraction.render import (
    pdf_page_parts as pdf_page_parts,
)

SCREEN_DPI = 110


def _screen(page: pdfium.PdfPage, dpi: int) -> Image.Image:
    width, height = page.get_size()
    scale = _scale(width, height, dpi)
    with closing(page.render(scale=scale)) as bitmap:  # pyright: ignore[reportArgumentType]
        return bitmap.to_pil().convert("RGB")


def page_preview(data: bytes, mime: str, index: int) -> bytes | None:
    """Page ``index`` (from 0) of an uploaded PDF or image as WebP for the screen."""
    if mime == PDF:
        with _PDFIUM, closing(pdfium.PdfDocument(data)) as pdf:
            if not 0 <= index < len(pdf):
                return None
            with closing(pdf[index]) as page:
                image = _screen(page, SCREEN_DPI)
    elif index == 0:
        image = open_image(data)
    else:
        return None
    with image:
        buffer = io.BytesIO()
        image.save(buffer, format="WEBP", quality=82)
        return buffer.getvalue()
