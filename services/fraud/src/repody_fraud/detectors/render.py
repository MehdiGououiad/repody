"""Shared, resource-bounded page rendering utilities for pure detectors."""

import io
import math
from contextlib import closing
from threading import Lock

import numpy as np
import pypdfium2 as pdfium
from PIL import Image

DEFAULT_PAGE_PIXELS = 16_000_000
DEFAULT_DOCUMENT_PIXELS = 40_000_000
_PDFIUM_LOCK = Lock()


def _fit_pdf_scale(width: float, height: float, scale: float, pixels: int) -> float:
    if not all(math.isfinite(value) and value > 0 for value in (width, height, scale)):
        raise ValueError("Invalid PDF page dimensions.")
    scale = min(scale, math.sqrt(pixels / width / height), pixels / max(width, height))
    # PDFium rounds raster dimensions up.
    while math.ceil(width * scale) * math.ceil(height * scale) > pixels:
        scale *= 0.99
    return scale


def render_pdf_pages(
    data: bytes,
    *,
    max_pages: int,
    dpi: int,
    max_pixels_per_page: int = DEFAULT_PAGE_PIXELS,
    max_total_pixels: int = DEFAULT_DOCUMENT_PIXELS,
) -> tuple[int, list[np.ndarray]]:
    """Copy bounded page rasters before releasing the process-wide PDFium lock."""
    pages: list[np.ndarray] = []
    remaining = max_total_pixels
    with _PDFIUM_LOCK, closing(pdfium.PdfDocument(data)) as doc:
        total = len(doc)
        count = min(total, max_pages)
        for index in range(count):
            if remaining <= 0:
                break
            # Reserve room for every requested page instead of exhausting the budget up front.
            page_pixels = min(max_pixels_per_page, max(1, remaining // (count - index)))
            with closing(doc[index]) as page:
                width, height = page.get_size()
                scale = _fit_pdf_scale(width, height, dpi / 72.0, page_pixels)
                with (
                    closing(page.render(scale=scale)) as bitmap,  # pyright: ignore[reportArgumentType]
                    bitmap.to_pil().convert("RGB") as image,
                ):
                    pages.append(np.array(image, dtype=np.uint8))
                    remaining -= image.width * image.height
    return total, pages


def render_pages_rgb(
    data: bytes,
    mime_type: str,
    *,
    max_pages: int = 10,
    dpi: int = 150,
    max_pixels_per_page: int = DEFAULT_PAGE_PIXELS,
    max_total_pixels: int = DEFAULT_DOCUMENT_PIXELS,
) -> list[np.ndarray]:
    """Render PDF pages or decode an image into HxWx3 uint8 RGB numpy arrays."""
    if mime_type == "application/pdf" or data.lstrip().startswith(b"%PDF-"):
        return render_pdf_pages(
            data,
            max_pages=max_pages,
            dpi=dpi,
            max_pixels_per_page=max_pixels_per_page,
            max_total_pixels=max_total_pixels,
        )[1]

    with Image.open(io.BytesIO(data)) as img:
        return [np.asarray(img.convert("RGB"), dtype=np.uint8)]


def encode_png(image: Image.Image) -> bytes:
    """Serialize a Pillow image to PNG bytes."""
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def render_heatmap_overlay(rgb: np.ndarray, anomaly_map: np.ndarray) -> bytes:
    """Render an RGBA Jet heatmap composited on top of ``rgb`` resized to match it."""
    import cv2

    height, width = rgb.shape[:2]
    norm = np.clip(anomaly_map, 0.0, 1.0)
    if norm.shape[:2] != (height, width):
        norm = cv2.resize(norm.astype(np.float32), (width, height), interpolation=cv2.INTER_LINEAR)
    u8 = (norm * 255.0).astype(np.uint8)
    colored_bgr = cv2.applyColorMap(u8, cv2.COLORMAP_JET)
    colored_rgb = cv2.cvtColor(colored_bgr, cv2.COLOR_BGR2RGB)
    alpha = (np.clip((norm - 0.15) / 0.85, 0.0, 1.0) * 180.0).astype(np.uint8)
    rgba = np.dstack([colored_rgb, alpha])
    base = Image.fromarray(rgb).convert("RGBA")
    composited = Image.alpha_composite(base, Image.fromarray(rgba, mode="RGBA"))
    return encode_png(composited)


def contours_to_normalized_bboxes(
    binary_mask: np.ndarray,
    *,
    min_area: int = 64,
    limit: int = 10,
) -> list[tuple[float, float, float, float]]:
    """Extract normalized ``(x1, y1, x2, y2)`` bounding boxes from a uint8 mask."""
    import cv2

    height, width = binary_mask.shape[:2]
    if height == 0 or width == 0:
        return []
    contours, _ = cv2.findContours(binary_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    boxes: list[tuple[int, tuple[float, float, float, float]]] = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        area = w * h
        if area < min_area:
            continue
        boxes.append(
            (
                area,
                (
                    round(x / width, 4),
                    round(y / height, 4),
                    round((x + w) / width, 4),
                    round((y + h) / height, 4),
                ),
            )
        )
    boxes.sort(key=lambda item: item[0], reverse=True)
    return [bbox for _, bbox in boxes[:limit]]
