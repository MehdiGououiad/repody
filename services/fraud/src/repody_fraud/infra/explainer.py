"""Swappable ``VisualExplainer`` implementations for cropped forensic VLM inspection.

Upgrades visual explanation to feed ``Qwen3-VL`` (Apache-2.0 via on-prem vLLM)
a 2.5x high-resolution raw hotspot crop paired with an adjacent same-row authentic
reference crop alongside structured Tier 1-3 finding context.
"""

from __future__ import annotations

import base64
import io

import httpx
import numpy as np
import structlog
from PIL import Image

from repody_common.contracts import FraudFinding
from repody_fraud.settings import get_settings

log = structlog.get_logger(__name__)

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

    buf = io.BytesIO()
    pil_crop.save(buf, format="PNG")
    return buf.getvalue()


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


def _format_structured_findings(findings: list[FraudFinding]) -> str:
    lines: list[str] = []
    for item in findings[:8]:
        parts = [
            f"Tier-{item.tier}",
            item.signal_class,
            item.signal_family,
            f"conf={item.confidence:.2f}",
        ]
        if item.page is not None:
            parts.append(f"p{item.page}")
        if item.field_path:
            parts.append(f"field={item.field_path}")
        lines.append(f"- [{' | '.join(parts)}] {item.code}: {item.detail}")
    return "\n".join(lines) if lines else "- No structured findings supplied."


class VllmVisualExplainer:
    """Optional Qwen3-VL Apache-2.0 explainer over an OpenAI-compatible on-prem vLLM server."""

    def __init__(self, *, base_url: str, api_key: str, model: str) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model

    async def explain_region(
        self,
        image_png: bytes,
        findings: list[FraudFinding],
        *,
        reference_crop_png: bytes | None = None,
    ) -> str | None:
        """Send a 2.5x hotspot crop + optional same-row reference crop to Qwen3-VL."""
        b64 = base64.b64encode(image_png).decode("ascii")
        structured_context = _format_structured_findings(findings)
        comparison_clause = (
            "Image 1 is a 2.5x magnified raw crop of the flagged hotspot; Image 2 is an adjacent "
            "same-row authentic reference crop from the same document. Compare typography "
            "(serifs, stroke weight, baseline alignment, kerning), background noise texture, and "
            "compression halos between Image 1 and Image 2."
            if reference_crop_png is not None
            else "Image 1 is a 2.5x magnified raw crop of the flagged hotspot. Inspect typography "
            "(stroke weight, baseline alignment, kerning), ink halos, and background texture."
        )
        prompt = (
            "You are a forensic document examiner preparing an audit note for a bank Four-Eyes "
            "reviewer. Write a concise, objective explanation grounded strictly in the visual "
            f"crops and Tier 1-3 signals below.\n\n{comparison_clause}\n\n"
            f"Structured Tier 1-3 Signals:\n{structured_context}"
        )

        content: list[dict[str, object]] = [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
        ]
        if reference_crop_png is not None:
            ref_b64 = base64.b64encode(reference_crop_png).decode("ascii")
            content.append(
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{ref_b64}"}}
            )

        payload = {
            "model": self._model,
            "max_tokens": 300,
            "temperature": 0.1,
            "messages": [{"role": "user", "content": content}],
        }
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(
                    f"{self._base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json=payload,
                )
                resp.raise_for_status()
                body = resp.json()
                return str(body["choices"][0]["message"]["content"]).strip()
        except Exception as exc:
            log.warning("visual_explainer_failed", error=repr(exc))
            return None


# Backward-compatible alias for existing imports.
OpenAIVisualExplainer = VllmVisualExplainer


def build_explainer() -> VllmVisualExplainer | None:
    """Instantiate configured Qwen3-VL explainer from settings, or None when disabled."""
    settings = get_settings()
    if not settings.explainer_base_url:
        return None
    key = settings.explainer_api_key.get_secret_value() if settings.explainer_api_key else "local"
    return VllmVisualExplainer(
        base_url=settings.explainer_base_url,
        api_key=key,
        model=settings.explainer_model,
    )
