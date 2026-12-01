"""Prepare bounded evidence crops for visual comparison."""

import numpy as np
from PIL import Image

from repody_fraud.detectors.render import encode_png

_MAX_CROP_SIDE_PX = 1536


def _encode_upscaled_png(crop_rgb: np.ndarray, upscale_factor: float) -> bytes:
    pil_crop = Image.fromarray(crop_rgb.astype(np.uint8), mode="RGB")
    ch, cw = crop_rgb.shape[:2]
    scale = max(1.0, float(upscale_factor))
    target_w = max(1, round(cw * scale))
    target_h = max(1, round(ch * scale))

    max_side = max(target_w, target_h)
    if max_side > _MAX_CROP_SIDE_PX:
        shrink = _MAX_CROP_SIDE_PX / max_side
        target_w = max(1, round(target_w * shrink))
        target_h = max(1, round(target_h * shrink))

    if (target_w, target_h) != (cw, ch):
        pil_crop = pil_crop.resize((target_w, target_h), Image.Resampling.LANCZOS)

    return encode_png(pil_crop)


def _compute_hotspot_box(
    w: int,
    h: int,
    bbox: tuple[float, float, float, float],
    pad_ratio: float,
) -> tuple[int, int, int, int]:
    nx1, ny1, nx2, ny2 = bbox
    nx1, nx2 = sorted((max(0.0, min(1.0, float(nx1))), max(0.0, min(1.0, float(nx2)))))
    ny1, ny2 = sorted((max(0.0, min(1.0, float(ny1))), max(0.0, min(1.0, float(ny2)))))

    raw_x1 = int(np.floor(nx1 * w))
    raw_y1 = int(np.floor(ny1 * h))
    raw_x2 = int(np.ceil(nx2 * w))
    raw_y2 = int(np.ceil(ny2 * h))

    bw = max(16, raw_x2 - raw_x1)
    bh = max(16, raw_y2 - raw_y1)
    pad_x = max(8, round(bw * max(0.0, pad_ratio)))
    pad_y = max(8, round(bh * max(0.0, pad_ratio)))

    hx1 = max(0, raw_x1 - pad_x)
    hy1 = max(0, raw_y1 - pad_y)
    hx2 = min(w, raw_x2 + pad_x)
    hy2 = min(h, raw_y2 + pad_y)
    if hx2 <= hx1:
        hx2 = min(w, hx1 + 16)
    if hy2 <= hy1:
        hy2 = min(h, hy1 + 16)
    return hx1, hy1, hx2, hy2


def _select_reference_box(
    w: int,
    h: int,
    hotspot_box: tuple[int, int, int, int],
) -> tuple[int, int, int, int] | None:
    hx1, hy1, hx2, hy2 = hotspot_box
    crop_w = hx2 - hx1
    crop_h = hy2 - hy1
    gap = max(8, round(0.08 * crop_w))

    # Prefer same-row adjacent left crop, then same-row right crop, then above/below fallback.
    candidates = (
        (hx1 - gap >= 24, max(0, hx1 - gap - crop_w), hy1, hx1 - gap, hy2, True),
        (w - (hx2 + gap) >= 24, hx2 + gap, hy1, min(w, hx2 + gap + crop_w), hy2, True),
        (hy1 - gap >= 24, hx1, max(0, hy1 - gap - crop_h), hx2, hy1 - gap, False),
        (h - (hy2 + gap) >= 24, hx1, hy2 + gap, hx2, min(h, hy2 + gap + crop_h), False),
    )
    for fits, rx1, ry1, rx2, ry2, is_horizontal in candidates:
        if not fits:
            continue
        span = (rx2 - rx1) if is_horizontal else (ry2 - ry1)
        if span >= 16:
            return rx1, ry1, rx2, ry2
    return None


def crop_hotspot_and_reference(
    page_rgb: np.ndarray,
    bbox: tuple[float, float, float, float],
    pad_ratio: float = 0.35,
    *,
    upscale_factor: float = 2.5,
) -> tuple[bytes, bytes | None]:
    """Crop a 2.5x high-res raw hotspot patch and an adjacent same-row reference patch.

    Args:
        page_rgb: ``HxWx3`` uint8 RGB array of the document page.
        bbox: Normalized ``(x1, y1, x2, y2)`` coordinates in ``[0, 1]``.
        pad_ratio: Fractional padding added around the hotspot bbox (default ``0.35``).
        upscale_factor: Lanczos magnification factor for fine typography inspection (default ``2.5``).

    Returns:
        ``(hotspot_png, reference_crop_png)`` where ``reference_crop_png`` is an adjacent
        non-overlapping same-row (or fallback same-column) crop of matching dimensions,
        or ``None`` if the hotspot spans the entire page.
    """
    if page_rgb.ndim != 3 or page_rgb.shape[2] != 3:
        raise ValueError("page_rgb must be an HxWx3 RGB array.")
    h, w = page_rgb.shape[:2]
    if h == 0 or w == 0:
        raise ValueError("page_rgb must be non-empty.")

    hx1, hy1, hx2, hy2 = _compute_hotspot_box(w, h, bbox, pad_ratio)
    hotspot_png = _encode_upscaled_png(page_rgb[hy1:hy2, hx1:hx2], upscale_factor)

    ref_box = _select_reference_box(w, h, (hx1, hy1, hx2, hy2))
    if ref_box is None:
        return hotspot_png, None

    rx1, ry1, rx2, ry2 = ref_box
    reference_png = _encode_upscaled_png(page_rgb[ry1:ry2, rx1:rx2], upscale_factor)
    return hotspot_png, reference_png
