"""Tier-3 document-safe classical DSP forensics.

Implements four low-FPR zero-weight visual forensic checks:
1. JPEG-native Q-table fingerprinting, 8x8 DCT block-grid alignment, and double-quantization (DQ)
   gated strictly to native JPEGs and extracted PDF JPEG XObjects (never rasterized vector PDFs).
2. Text- and ink-edge-masked 2D Haar-HH + SRM residual noise consistency.
3. SIFT + AKAZE copy-move clone detection with dense ZNCC (>= 0.85 over >= 24x24 px) verification
   and periodic structural-grid suppression. Narrow matches are contextual evidence.
4. Notched 2D FFT Moire & specular glare screen-replay detection (0/90-degree text harmonics
   notched out) for mobile KYC photo/ID uploads.
"""

from __future__ import annotations

import hashlib
import io
from collections.abc import Sequence
from typing import Any, overload

import cv2
import numpy as np
import structlog
from PIL import Image
from scipy.fft import dct

from repody_common.contracts import ArtifactRef, FraudFinding
from repody_fraud.detectors.ingest import (
    EmbeddedImageInfo,
    NormalizedDocument,
    PdfTextBlock,
    normalize_document,
)
from repody_fraud.detectors.render import (
    contours_to_normalized_bboxes,
    render_heatmap_overlay,
)
from repody_fraud.schemas.analyses import DetectorResult, GeneratedEvidence

log = structlog.get_logger(__name__)

_JPEG_MIMES = frozenset({"image/jpeg", "image/jpg"})
_PHOTO_MIMES = frozenset({"image/jpeg", "image/jpg", "image/webp"})
_CLONE_CELL_SIZE = 8

# Standard Annex-K IJG baseline luminance quantization table (zigzag-free natural 8x8 order).
_IJG_BASE_LUMA = np.array(
    [
        16,
        11,
        10,
        16,
        24,
        40,
        51,
        61,
        12,
        12,
        14,
        19,
        26,
        58,
        60,
        55,
        14,
        13,
        16,
        24,
        40,
        57,
        69,
        56,
        14,
        17,
        22,
        29,
        51,
        87,
        80,
        62,
        18,
        22,
        37,
        56,
        68,
        109,
        103,
        77,
        24,
        35,
        55,
        64,
        81,
        104,
        113,
        92,
        49,
        64,
        78,
        87,
        103,
        121,
        120,
        101,
        72,
        92,
        95,
        98,
        112,
        100,
        103,
        99,
    ],
    dtype=np.float32,
)

# Standard 5x5 SRM KV high-pass residual kernel.
_SRM_KV_KERNEL = (
    np.array(
        [
            [-1, 2, -2, 2, -1],
            [2, -6, 8, -6, 2],
            [-2, 8, -12, 8, -2],
            [2, -6, 8, -6, 2],
            [-1, 2, -2, 2, -1],
        ],
        dtype=np.float32,
    )
    / 12.0
)


def _ijg_scaled_table(quality: int) -> np.ndarray:
    q = max(1, min(100, quality))
    scale = 5000.0 / q if q < 50 else 200.0 - 2.0 * q
    return np.clip(np.floor((_IJG_BASE_LUMA * scale + 50.0) / 100.0), 1.0, 255.0)


def _fingerprint_q_table(
    quant_tables: dict[int, tuple[int, ...]] | None,
) -> dict[str, Any]:
    """Estimate JPEG quality and detect non-standard Q-tables (e.g., Photoshop / custom encoders)."""
    if not quant_tables or 0 not in quant_tables or len(quant_tables[0]) != 64:
        return {"available": False}

    luma = np.asarray(quant_tables[0], dtype=np.float32)
    best_q = 75
    best_mae = float("inf")
    for q in range(40, 101):
        mae = float(np.mean(np.abs(luma - _ijg_scaled_table(q))))
        if mae < best_mae:
            best_mae = mae
            best_q = q

    is_standard_ijg = best_mae <= 1.25
    profile = f"ijg_q{best_q}" if is_standard_ijg else "custom_non_ijg"
    return {
        "available": True,
        "estimated_quality": best_q,
        "ijg_mae": round(best_mae, 3),
        "is_standard_ijg": is_standard_ijg,
        "profile": profile,
    }


def _build_ink_and_text_mask(
    rgb: np.ndarray,
    text_blocks: Sequence[PdfTextBlock],
    page_num: int,
) -> np.ndarray:
    """Build a boolean exclusion mask covering PDF text blocks, dark ink, and crisp vector edges."""
    h, w = rgb.shape[:2]
    mask = np.zeros((h, w), dtype=bool)

    for block in text_blocks:
        if block.page != page_num:
            continue
        x1, y1, x2, y2 = block.bbox
        px1 = max(0, int(x1 * w) - 4)
        py1 = max(0, int(y1 * h) - 4)
        px2 = min(w, int(np.ceil(x2 * w)) + 4)
        py2 = min(h, int(np.ceil(y2 * h)) + 4)
        if px2 > px1 and py2 > py1:
            mask[py1:py2, px1:px2] = True

    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    grad_kernel = np.ones((3, 3), dtype=np.uint8)
    morph_grad = cv2.morphologyEx(gray, cv2.MORPH_GRADIENT, grad_kernel)
    edge_mask = morph_grad > 18

    if float(np.median(gray)) > 175.0:
        # Exclude dark typography, logos, borders, and barcodes on bright paper backgrounds.
        ink_mask = gray < 150
        combined_u8 = ((edge_mask | ink_mask).astype(np.uint8)) * 255
    else:
        combined_u8 = (edge_mask.astype(np.uint8)) * 255

    dilate_kernel = np.ones((5, 5), dtype=np.uint8)
    dilated = cv2.dilate(combined_u8, dilate_kernel, iterations=1) > 0
    return mask | dilated


def _compute_dct_double_quantization_score(gray: np.ndarray) -> float:
    """Estimate JPEG double-quantization comb periodicity on 8x8 DCT AC coefficients."""
    h, w = gray.shape
    bh = (h // 8) * 8
    bw = (w // 8) * 8
    if bh < 32 or bw < 32:
        return 0.0

    cropped = gray[:bh, :bw].astype(np.float32) - 128.0
    blocks = cropped.reshape(bh // 8, 8, bw // 8, 8).transpose(0, 2, 1, 3)
    dct_blocks = np.asarray(
        dct(np.asarray(dct(blocks, axis=-1, norm="ortho")), axis=-2, norm="ortho"),
        dtype=np.float32,
    )

    # Low-frequency AC modes (0,1), (1,0), (1,1) carry the strongest DQ histogram signature.
    ac_modes = (
        dct_blocks[:, :, 0, 1].ravel(),
        dct_blocks[:, :, 1, 0].ravel(),
        dct_blocks[:, :, 1, 1].ravel(),
    )
    scores: list[float] = []
    for coeffs in ac_modes:
        non_zero = coeffs[np.abs(coeffs) >= 2.0]
        if non_zero.size < 120:
            continue
        rounded = np.clip(np.round(non_zero).astype(np.int32), -40, 40)
        hist, _ = np.histogram(rounded, bins=np.arange(-40, 42))
        # Ignore DC/zero bin at index 40 and inspect active AC range.
        hist = hist.astype(np.float32)
        hist[40] = 0.0
        total = float(hist.sum())
        if total < 100.0:
            continue
        # Comb-gap periodicity: compare local minima vs neighbor mean across populated bins.
        nz_idx = np.nonzero(hist >= 2.0)[0]
        if nz_idx.size < 8:
            continue
        lo, hi = int(nz_idx[0]), int(nz_idx[-1])
        span = hist[lo : hi + 1]
        if span.size < 6:
            continue
        interior = span[1:-1]
        neighbor_avg = 0.5 * (span[:-2] + span[2:])
        empty_gaps = (interior <= 0.15 * neighbor_avg) & (neighbor_avg >= 4.0)
        gap_ratio = float(empty_gaps.mean())
        scores.append(gap_ratio)

    return float(max(scores)) if scores else 0.0


def _compute_block_grid_alignment_map(
    gray: np.ndarray,
    exclude_mask: np.ndarray,
    *,
    tile: int = 32,
) -> tuple[np.ndarray, float]:
    """Detect localized 8x8 JPEG block-artifact-grid (BAG) phase disruption."""
    h, w = gray.shape
    if h < 64 or w < 64:
        return np.zeros((h, w), dtype=np.float32), 0.0

    # Absolute second-order cross-boundary jump along X and Y.
    gx = np.abs(np.diff(gray, axis=1))
    gy = np.abs(np.diff(gray, axis=0))
    gh = h // tile
    gw = w // tile
    if gh < 2 or gw < 2:
        return np.zeros((h, w), dtype=np.float32), 0.0

    grid_scores = np.full((gh, gw), np.nan, dtype=np.float32)
    for r in range(gh):
        r0, r1 = r * tile, (r + 1) * tile
        for c in range(gw):
            c0, c1 = c * tile, (c + 1) * tile
            valid_ratio = float((~exclude_mask[r0:r1, c0:c1]).mean())
            if valid_ratio < 0.35:
                continue
            sub_x = gx[r0:r1, c0 : min(c1, w - 1)]
            sub_y = gy[r0 : min(r1, h - 1), c0:c1]
            # Column indices 7, 15, 23... separate 8x8 JPEG blocks.
            x_idx = np.arange(c0, min(c1, w - 1))
            y_idx = np.arange(r0, min(r1, h - 1))
            on_x = sub_x[:, (x_idx % 8) == 7]
            off_x = sub_x[:, ((x_idx % 8) == 3)]
            on_y = sub_y[(y_idx % 8) == 7, :]
            off_y = sub_y[(y_idx % 8) == 3, :]
            if on_x.size == 0 or off_x.size == 0 or on_y.size == 0 or off_y.size == 0:
                continue
            ratio_x = float(on_x.mean() - off_x.mean())
            ratio_y = float(on_y.mean() - off_y.mean())
            grid_scores[r, c] = 0.5 * (ratio_x + ratio_y)

    valid_vals = grid_scores[~np.isnan(grid_scores)]
    if valid_vals.size < 8:
        return np.zeros((h, w), dtype=np.float32), 0.0

    med = float(np.median(valid_vals))
    mad = max(float(np.median(np.abs(valid_vals - med))), 0.35)
    z_grid = np.zeros_like(grid_scores, dtype=np.float32)
    valid_mask = ~np.isnan(grid_scores)
    z_grid[valid_mask] = np.abs(grid_scores[valid_mask] - med) / (1.4826 * mad)

    peak_z = float(z_grid.max())
    norm = np.clip((z_grid - 3.0) / 6.0, 0.0, 1.0).astype(np.float32)
    return cv2.resize(norm, (w, h), interpolation=cv2.INTER_LINEAR), peak_z


def _analyze_native_jpeg_forensics(
    jpeg_bytes: bytes,
    quant_tables: dict[int, tuple[int, ...]] | None,
    *,
    text_blocks: Sequence[PdfTextBlock],
    page_num: int,
) -> tuple[np.ndarray, float, float, float, dict[str, Any]]:
    """Run JPEG-native ELA + 8x8 DCT BAG + DQ forensics strictly on native JPEG streams."""
    with Image.open(io.BytesIO(jpeg_bytes)) as pil_img:
        if quant_tables is None:
            raw_q = getattr(pil_img, "quantization", None)
            if isinstance(raw_q, dict) and raw_q:
                quant_tables = {int(k): tuple(int(v) for v in vals) for k, vals in raw_q.items()}
        rgb = np.asarray(pil_img.convert("RGB"), dtype=np.uint8)

    h, w = rgb.shape[:2]
    q_profile = _fingerprint_q_table(quant_tables)
    if h < 48 or w < 48:
        return np.zeros((h, w), dtype=np.float32), 0.0, 0.0, 0.0, q_profile

    exclude_mask = _build_ink_and_text_mask(rgb, text_blocks, page_num)
    recomp_q = int(q_profile.get("estimated_quality", 90)) if q_profile.get("available") else 90
    recomp_q = max(75, min(95, recomp_q))

    buf = io.BytesIO()
    Image.fromarray(rgb).save(buf, format="JPEG", quality=recomp_q)
    buf.seek(0)
    recompressed = np.asarray(Image.open(buf).convert("RGB"), dtype=np.float32)
    diff = np.abs(rgb.astype(np.float32) - recompressed).mean(axis=2)

    # Mask crisp ink/text edges before computing ELA statistics.
    unmasked_diff = diff[~exclude_mask]
    if unmasked_diff.size < 256 or float(unmasked_diff.max()) <= 1.5:
        ela_map = np.zeros((h, w), dtype=np.float32)
        ela_peak_z = 0.0
    else:
        med = float(np.median(unmasked_diff))
        mad = max(float(np.median(np.abs(unmasked_diff - med))), 0.45)
        z_pixels = np.where(exclude_mask, 0.0, np.maximum(0.0, (diff - med) / (1.4826 * mad)))
        ela_peak_z = float(np.percentile(z_pixels[~exclude_mask], 99.8))
        ela_map = np.clip((z_pixels - 3.0) / 7.0, 0.0, 1.0).astype(np.float32)

    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    dq_score = _compute_dct_double_quantization_score(gray)
    grid_map, grid_peak_z = _compute_block_grid_alignment_map(gray, exclude_mask)

    combined_map = np.maximum(ela_map, grid_map)
    return combined_map, ela_peak_z, dq_score, grid_peak_z, q_profile


def _compute_text_masked_noise_map(
    rgb: np.ndarray,
    exclude_mask: np.ndarray,
    *,
    block: int = 32,
) -> tuple[np.ndarray, float]:
    """Compute text-masked 2D Haar-HH + SRM KV residual local noise consistency map."""
    h, w = rgb.shape[:2]
    if h < block * 2 or w < block * 2:
        return np.zeros((h, w), dtype=np.float32), 0.0

    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)

    # 2D Haar wavelet HH diagonal detail sub-band.
    eh, ew = (h // 2) * 2, (w // 2) * 2
    g = gray[:eh, :ew]
    haar_hh = 0.5 * (g[0::2, 0::2] - g[0::2, 1::2] - g[1::2, 0::2] + g[1::2, 1::2])
    haar_full = cv2.resize(np.abs(haar_hh), (w, h), interpolation=cv2.INTER_NEAREST)

    # 5x5 SRM KV high-pass residual clipped to suppress extreme outlier edges.
    srm_res = np.abs(np.clip(cv2.filter2D(gray, cv2.CV_32F, _SRM_KV_KERNEL), -4.0, 4.0))
    residual = 0.5 * haar_full + 0.5 * srm_res

    gh = h // block
    gw = w // block
    grid = np.full((gh, gw), np.nan, dtype=np.float32)

    for r in range(gh):
        r0, r1 = r * block, (r + 1) * block
        for c in range(gw):
            c0, c1 = c * block, (c + 1) * block
            valid_mask = ~exclude_mask[r0:r1, c0:c1]
            if float(valid_mask.mean()) < 0.40:
                continue
            patch_vals = residual[r0:r1, c0:c1][valid_mask]
            # Robust scale via MAD of residual inside the unmasked background block.
            p_med = float(np.median(patch_vals))
            p_mad = float(np.median(np.abs(patch_vals - p_med)))
            grid[r, c] = 1.4826 * p_mad + 0.5 * float(np.std(patch_vals))

    valid_blocks = grid[~np.isnan(grid)]
    if valid_blocks.size < 12:
        return np.zeros((h, w), dtype=np.float32), 0.0

    # Guard against clean white-background digital PDFs whose unmasked background is noiseless.
    if float(np.percentile(valid_blocks, 95)) < 0.8 or float(valid_blocks.max()) < 1.5:
        return np.zeros((h, w), dtype=np.float32), 0.0

    med = float(np.median(valid_blocks))
    mad = max(float(np.median(np.abs(valid_blocks - med))), 0.20)
    z_grid = np.zeros((gh, gw), dtype=np.float32)
    valid_cells = ~np.isnan(grid)
    delta = np.abs(grid[valid_cells] - med)
    # Require meaningful absolute noise jump in addition to high MAD z-score.
    z_vals = np.where(delta >= 1.5, delta / (1.4826 * mad), 0.0)
    z_grid[valid_cells] = z_vals

    peak_z = float(z_grid.max())
    norm_grid = np.clip((z_grid - 3.0) / 7.0, 0.0, 1.0).astype(np.float32)
    return cv2.resize(norm_grid, (w, h), interpolation=cv2.INTER_LINEAR), peak_z


def _dense_zncc(patch_a: np.ndarray, patch_b: np.ndarray) -> float:
    """Compute dense Zero-Mean Normalized Cross-Correlation with 2D-texture guard."""
    if patch_a.shape != patch_b.shape or patch_a.shape[0] < 24 or patch_a.shape[1] < 24:
        return 0.0
    a = patch_a.astype(np.float32)
    b = patch_b.astype(np.float32)
    std_a = float(np.std(a))
    std_b = float(np.std(b))
    if std_a < 12.0 or std_b < 12.0:
        return 0.0

    # Reject 1D horizontal/vertical lines, table borders, and margin rules.
    gx_a = float(np.std(np.diff(a, axis=1)))
    gy_a = float(np.std(np.diff(a, axis=0)))
    if gx_a < 4.0 or gy_a < 4.0:
        return 0.0

    # Reject sparse crisp vector typography / checkboxes / borders on pure white paper.
    if float(np.median(a)) > 230.0:
        bright_ratio = float((a > 230.0).mean())
        midtone_ratio = float(((a >= 40.0) & (a <= 220.0)).mean())
        if bright_ratio > 0.78 or midtone_ratio < 0.08:
            return 0.0

    a_zm = a - float(a.mean())
    b_zm = b - float(b.mean())
    denom = float(np.linalg.norm(a_zm) * np.linalg.norm(b_zm))
    if denom <= 1e-6:
        return 0.0
    return float(np.sum(a_zm * b_zm) / denom)


def _extract_patch(gray: np.ndarray, cx: float, cy: float, half: int) -> np.ndarray | None:
    h, w = gray.shape
    x0 = round(cx) - half
    y0 = round(cy) - half
    x1 = x0 + 2 * half
    y1 = y0 + 2 * half
    if x0 < 0 or y0 < 0 or x1 > w or y1 > h:
        return None
    return gray[y0:y1, x0:x1]


def _build_pdf_text_mask(
    h: int,
    w: int,
    text_blocks: Sequence[PdfTextBlock],
    page_num: int,
) -> np.ndarray:
    mask = np.zeros((h, w), dtype=bool)
    for block in text_blocks:
        if block.page != page_num:
            continue
        x1, y1, x2, y2 = block.bbox
        px1 = max(0, int(x1 * w) - 6)
        py1 = max(0, int(y1 * h) - 6)
        px2 = min(w, int(np.ceil(x2 * w)) + 6)
        py2 = min(h, int(np.ceil(y2 * h)) + 6)
        if px2 > px1 and py2 > py1:
            mask[py1:py2, px1:px2] = True
    return mask


def _extract_valid_clone_candidates(
    keypoints: Sequence[cv2.KeyPoint],
    group: Sequence[cv2.DMatch],
    max_distance: float,
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    candidates: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for m in group:
        if m.queryIdx == m.trainIdx or m.distance > max_distance:
            continue
        p1 = (float(keypoints[m.queryIdx].pt[0]), float(keypoints[m.queryIdx].pt[1]))
        p2 = (float(keypoints[m.trainIdx].pt[0]), float(keypoints[m.trainIdx].pt[1]))
        if float(np.hypot(p1[0] - p2[0], p1[1] - p2[1])) >= 28.0:
            candidates.append((p1, p2))
    return candidates


def _both_in_pdf_text_mask(
    p1: tuple[float, float],
    p2: tuple[float, float],
    h: int,
    w: int,
    pdf_text_mask: np.ndarray | None,
) -> bool:
    if pdf_text_mask is None:
        return False
    x1i = min(w - 1, max(0, round(p1[0])))
    y1i = min(h - 1, max(0, round(p1[1])))
    x2i = min(w - 1, max(0, round(p2[0])))
    y2i = min(h - 1, max(0, round(p2[1])))
    return bool(pdf_text_mask[y1i, x1i] and pdf_text_mask[y2i, x2i])


def _is_header_footer_repeat(
    p1: tuple[float, float],
    p2: tuple[float, float],
    h: int,
    margin_y: float,
) -> bool:
    if abs(p1[1] - p2[1]) >= 4.0:
        return False
    in_top = p1[1] < margin_y and p2[1] < margin_y
    in_bottom = p1[1] > h - margin_y and p2[1] > h - margin_y
    return in_top or in_bottom


def _verify_clone_pair(
    gray: np.ndarray,
    p1: tuple[float, float],
    p2: tuple[float, float],
    *,
    margin_y: float,
    pdf_text_mask: np.ndarray | None,
    patch_half: int,
    zncc_threshold: float,
) -> tuple[tuple[int, int], tuple[tuple[float, float], tuple[float, float], float]] | None:
    h, w = gray.shape
    # Skip pairs where both keypoints lie inside native PDF vector text blocks
    # (repeated words/columns across table rows are rendered typography, not bitmap clones).
    if _both_in_pdf_text_mask(p1, p2, h, w, pdf_text_mask):
        return None
    # Suppress identical header/footer margin strip repeats.
    if _is_header_footer_repeat(p1, p2, h, margin_y):
        return None

    patch1 = _extract_patch(gray, p1[0], p1[1], patch_half)
    patch2 = _extract_patch(gray, p2[0], p2[1], patch_half)
    if patch1 is None or patch2 is None:
        return None

    corr = _dense_zncc(patch1, patch2)
    if corr < zncc_threshold:
        return None

    # Canonicalize displacement direction so (p1->p2) and (p2->p1) share one bucket.
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    if dx < 0 or (dx == 0 and dy < 0):
        p1, p2 = p2, p1
        dx, dy = -dx, -dy

    offset = (round(dx / 10.0), round(dy / 10.0))
    return offset, (p1, p2, corr)


def _collect_verified_clone_buckets(
    gray: np.ndarray,
    keypoints: Sequence[cv2.KeyPoint],
    matches: Sequence[Sequence[cv2.DMatch]],
    *,
    max_distance: float,
    pdf_text_mask: np.ndarray | None = None,
    patch_half: int = 14,
    zncc_threshold: float = 0.85,
) -> dict[tuple[int, int], list[tuple[tuple[float, float], tuple[float, float], float]]]:
    """Filter self-matches via displacement, periodic-grid suppression, and dense ZNCC >= 0.85."""
    margin_y = 0.06 * gray.shape[0]
    buckets: dict[
        tuple[int, int], list[tuple[tuple[float, float], tuple[float, float], float]]
    ] = {}

    for group in matches:
        # Count distinct valid target displacements for this query keypoint to suppress grids.
        valid_candidates = _extract_valid_clone_candidates(keypoints, group, max_distance)
        # Keypoints matching >= 4 distinct distant locations usually belong to repetitive grids/glyphs.
        if len(valid_candidates) >= 4:
            continue

        for p1, p2 in valid_candidates:
            verified = _verify_clone_pair(
                gray,
                p1,
                p2,
                margin_y=margin_y,
                pdf_text_mask=pdf_text_mask,
                patch_half=patch_half,
                zncc_threshold=zncc_threshold,
            )
            if verified is not None:
                offset, entry = verified
                buckets.setdefault(offset, []).append(entry)
                break

    return buckets


def _create_secondary_copy_move_detector() -> tuple[Any, float]:
    akaze_factory: Any = getattr(cv2, "AKAZE_create", None)
    if akaze_factory is None:
        akaze_cls = getattr(cv2, "AKAZE", None)
        akaze_factory = getattr(akaze_cls, "create", None) if akaze_cls is not None else None
    if callable(akaze_factory):
        return akaze_factory(), 48.0
    return cv2.ORB.create(nfeatures=1200), 24.0


def _merge_keypoint_clone_buckets(
    gray: np.ndarray,
    detector: Any,
    norm_type: int,
    max_distance: float,
    pdf_text_mask: np.ndarray | None,
    all_buckets: dict[
        tuple[int, int], list[tuple[tuple[float, float], tuple[float, float], float]]
    ],
) -> None:
    keypoints, descriptors = detector.detectAndCompute(gray, None)
    if descriptors is None or len(keypoints) < 8:
        return
    matcher = cv2.BFMatcher(norm_type, crossCheck=False)
    k = min(5, len(keypoints))
    buckets = _collect_verified_clone_buckets(
        gray,
        keypoints,
        matcher.knnMatch(descriptors, descriptors, k=k),
        max_distance=max_distance,
        pdf_text_mask=pdf_text_mask,
    )
    for offset, items in buckets.items():
        all_buckets.setdefault(offset, []).extend(items)


type _ClonePair = tuple[tuple[float, float], tuple[float, float], float]


def _largest_supported_clone_region(pairs: list[_ClonePair], min_side: float) -> list[_ClonePair]:
    """Find a connected group of correspondences with spatial extent in both images."""
    if len(pairs) < 6:
        return []

    source = np.array([p1 for p1, _p2, _corr in pairs], dtype=np.float32)
    target = np.array([p2 for _p1, p2, _corr in pairs], dtype=np.float32)
    cells = (source // _CLONE_CELL_SIZE).astype(np.int32)
    x_cells, y_cells = (cells - cells.min(axis=0)).T
    grid = np.zeros((int(y_cells.max()) + 1, int(x_cells.max()) + 1), dtype=np.uint8)
    grid[y_cells, x_cells] = 1
    # Join nearby verified patches on a coarse grid. Distant table corners with the same
    # displacement must not create a single supported region.
    _, labels = cv2.connectedComponents(cv2.dilate(grid, np.ones((3, 3), dtype=np.uint8)))
    membership = labels[y_cells, x_cells]
    best: list[_ClonePair] = []
    for label in np.unique(membership):
        indices = np.flatnonzero(membership == label)
        if len(indices) < 6 or len(indices) <= len(best):
            continue
        # The shorter side of an oriented rectangle rejects thin strips on skewed scans.
        source_sides = cv2.minAreaRect(source[indices])[1]
        target_sides = cv2.minAreaRect(target[indices])[1]
        if min(*source_sides, *target_sides) >= min_side:
            best = [pairs[index] for index in indices]
    return best


def _select_best_clone_bucket(
    all_buckets: dict[tuple[int, int], list[_ClonePair]], min_side: float
) -> tuple[list[_ClonePair], bool]:
    best_pairs: list[_ClonePair] = []
    best_supported = False
    for items in all_buckets.values():
        seen_cells: set[tuple[int, int]] = set()
        unique: list[_ClonePair] = []
        for p1, p2, corr in items:
            cell = (int(p1[0] // _CLONE_CELL_SIZE), int(p1[1] // _CLONE_CELL_SIZE))
            if cell not in seen_cells:
                seen_cells.add(cell)
                unique.append((p1, p2, corr))
        region = _largest_supported_clone_region(unique, min_side)
        candidate = region or unique
        if (bool(region), len(candidate)) > (best_supported, len(best_pairs)):
            best_pairs = candidate
            best_supported = bool(region)
    return best_pairs, best_supported


def _render_clone_mask(
    h: int,
    w: int,
    pairs: Sequence[tuple[tuple[float, float], tuple[float, float], float]],
) -> np.ndarray:
    binary = np.zeros((h, w), dtype=np.uint8)
    for p1, p2, _corr in pairs:
        for pt in (p1, p2):
            cv2.rectangle(
                binary,
                (max(0, int(pt[0]) - 14), max(0, int(pt[1]) - 14)),
                (min(w - 1, int(pt[0]) + 14), min(h - 1, int(pt[1]) + 14)),
                255,
                -1,
            )
    return binary


def _detect_copy_move_sift_akaze(
    rgb: np.ndarray,
    *,
    text_blocks: Sequence[PdfTextBlock] = (),
    page_num: int = 1,
) -> tuple[int, float, bool, list[tuple[float, float, float, float]], np.ndarray]:
    """Detect copy-move cloning via SIFT + AKAZE verified by dense ZNCC over >= 24x24 px patches."""
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    h, w = gray.shape
    empty_mask = np.zeros((h, w), dtype=np.float32)
    if h < 64 or w < 64:
        return 0, 0.0, False, [], empty_mask

    pdf_text_mask = _build_pdf_text_mask(h, w, text_blocks, page_num) if text_blocks else None
    all_buckets: dict[
        tuple[int, int], list[tuple[tuple[float, float], tuple[float, float], float]]
    ] = {}

    # 1. Primary: SIFT (scale/rotation invariant, Apache-2.0/BSD, patent expired 2020).
    _merge_keypoint_clone_buckets(
        gray,
        cv2.SIFT.create(nfeatures=1500),
        cv2.NORM_L2,
        140.0,
        pdf_text_mask,
        all_buckets,
    )

    # 2. Secondary: AKAZE when available in the OpenCV build (with ZNCC-verified ORB fallback
    # on OpenCV 5.x headless builds where AKAZE is omitted from core).
    best_so_far = max((len(v) for v in all_buckets.values()), default=0)
    if best_so_far < 6:
        secondary, sec_max_dist = _create_secondary_copy_move_detector()
        _merge_keypoint_clone_buckets(
            gray,
            secondary,
            cv2.NORM_HAMMING,
            sec_max_dist,
            pdf_text_mask,
            all_buckets,
        )

    # Scale with raster resolution so a re-export of a page needs similar spatial support.
    best_pairs, supported = _select_best_clone_bucket(all_buckets, max(12.0, 0.025 * min(h, w)))
    if len(best_pairs) < 6:
        return len(best_pairs), 0.0, False, [], empty_mask

    # Require spatial extent >= 12 px to suppress tiny single-feature coincidences.
    pts1 = np.array([p[0] for p in best_pairs], dtype=np.float32)
    span = float(np.hypot(float(np.ptp(pts1[:, 0])), float(np.ptp(pts1[:, 1]))))
    if span < 12.0:
        return len(best_pairs), 0.0, False, [], empty_mask

    mean_zncc = float(np.mean([p[2] for p in best_pairs]))
    binary = _render_clone_mask(h, w, best_pairs)
    boxes = contours_to_normalized_bboxes(binary, min_area=576, limit=6)
    return len(best_pairs), mean_zncc, supported, boxes, (binary > 0).astype(np.float32)


def _detect_screen_replay_moire(rgb: np.ndarray) -> tuple[float, float, bool]:
    """Detect off-axis screen-replay Moire peaks via 0/90-degree notched 2D FFT + specular glare."""
    h, w = rgb.shape[:2]
    n = min(512, h, w)
    if n < 128:
        return 0.0, 0.0, False

    y0 = (h - n) // 2
    x0 = (w - n) // 2
    crop_rgb = rgb[y0 : y0 + n, x0 : x0 + n]
    gray = cv2.cvtColor(crop_rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)

    median_luma = float(np.median(gray))
    if median_luma < 195.0:
        glare_pixels = (
            (crop_rgb[:, :, 0] > 248) & (crop_rgb[:, :, 1] > 248) & (crop_rgb[:, :, 2] > 248)
        )
        glare_ratio = float(glare_pixels.mean())
    else:
        glare_ratio = 0.0

    # Skip near-flat surfaces with negligible visual contrast.
    if float(np.std(gray)) < 4.0:
        return 0.0, glare_ratio, False

    win_1d = np.hanning(n).astype(np.float32)
    windowed = (gray - float(gray.mean())) * np.outer(win_1d, win_1d)
    spectrum = np.fft.fftshift(np.fft.fft2(windowed))
    log_mag = np.log1p(np.abs(spectrum)).astype(np.float32)

    cy, cx = n // 2, n // 2
    yy, xx = np.ogrid[:n, :n]
    dy = (yy - cy).astype(np.float32)
    dx = (xx - cx).astype(np.float32)
    radius = np.hypot(dy, dx)
    angle_deg = np.abs(np.degrees(np.arctan2(dy, dx)))

    # Notch out 0-degree (horizontal) and 90-degree (vertical) text-line harmonics (+/- 12 deg).
    near_horiz = (angle_deg <= 12.0) | (angle_deg >= 168.0)
    near_vert = np.abs(angle_deg - 90.0) <= 12.0
    half = n / 2.0
    annulus = (radius >= 0.12 * half) & (radius <= 0.85 * half) & (~near_horiz) & (~near_vert)

    if int(annulus.sum()) < 256:
        return 0.0, glare_ratio, False

    # Subtract radial ring median to isolate sharp periodic interference spikes from 1/f roll-off.
    r_int = np.rint(radius).astype(np.int32)
    z_map = np.zeros((n, n), dtype=np.float32)
    r_min = int(np.floor(0.12 * half))
    r_max = int(np.ceil(0.85 * half))
    for r_bin in range(r_min, r_max + 1):
        ring_mask = annulus & (r_int == r_bin)
        if int(ring_mask.sum()) < 16:
            continue
        vals = log_mag[ring_mask]
        med = float(np.median(vals))
        mad = max(float(np.median(np.abs(vals - med))), 0.18)
        z_map[ring_mask] = (vals - med) / (1.4826 * mad)

    # Enforce exact fftshift conjugate symmetry: DC is at (n//2, n//2), so the conjugate of
    # (y, x) is (n - y, n - x) for 1 <= y, x < n.
    sym_z = np.zeros_like(z_map)
    sym_z[1:, 1:] = np.minimum(z_map[1:, 1:], z_map[n - 1 : 0 : -1, n - 1 : 0 : -1])
    peak_z = float(sym_z.max())

    detected = peak_z >= 6.8 or (peak_z >= 5.2 and glare_ratio >= 0.015)
    return peak_z, glare_ratio, detected


def _map_sub_bbox_to_page(
    sub_bbox: tuple[float, float, float, float],
    parent_bbox: tuple[float, float, float, float] | None,
) -> tuple[float, float, float, float]:
    if parent_bbox is None:
        return sub_bbox
    px1, py1, px2, py2 = parent_bbox
    pw = max(0.0, px2 - px1)
    ph = max(0.0, py2 - py1)
    sx1, sy1, sx2, sy2 = sub_bbox
    return (
        round(px1 + sx1 * pw, 4),
        round(py1 + sy1 * ph, 4),
        round(px1 + sx2 * pw, 4),
        round(py1 + sy2 * ph, 4),
    )


def _project_anomaly_onto_heatmap(
    jpeg_heatmap: np.ndarray,
    anom_map: np.ndarray,
    bbox: tuple[float, float, float, float] | None,
) -> np.ndarray:
    h, w = jpeg_heatmap.shape[:2]
    if bbox is None:
        resized = cv2.resize(anom_map, (w, h), interpolation=cv2.INTER_LINEAR)
        return np.maximum(jpeg_heatmap, resized)

    px1 = max(0, int(bbox[0] * w))
    py1 = max(0, int(bbox[1] * h))
    px2 = min(w, int(np.ceil(bbox[2] * w)))
    py2 = min(h, int(np.ceil(bbox[3] * h)))
    if px2 > px1 and py2 > py1:
        resized = cv2.resize(anom_map, (px2 - px1, py2 - py1), interpolation=cv2.INTER_LINEAR)
        jpeg_heatmap[py1:py2, px1:px2] = np.maximum(jpeg_heatmap[py1:py2, px1:px2], resized)
    return jpeg_heatmap


def _evaluate_single_jpeg_target(
    img: EmbeddedImageInfo,
    text_blocks: Sequence[PdfTextBlock],
    page_num: int,
) -> tuple[FraudFinding, np.ndarray] | None:
    try:
        anom_map, ela_z, dq_score, grid_z, q_profile = _analyze_native_jpeg_forensics(
            img.raw_bytes,
            img.quantization_tables,
            text_blocks=text_blocks,
            page_num=page_num,
        )
    except Exception as exc:
        log.debug("jpeg_forensics_skipped", page=page_num, xobject=img.name, error=repr(exc))
        return None

    # Trigger only on strong localized JPEG editing or double-quantization + block-grid mismatch.
    is_ela_spike = ela_z >= 8.5
    is_dq_grid = dq_score >= 0.28 and (grid_z >= 5.5 or ela_z >= 6.0)
    if not (is_ela_spike or is_dq_grid):
        return None

    boxes = contours_to_normalized_bboxes(
        (anom_map >= 0.55).astype(np.uint8) * 255,
        min_area=120,
        limit=3,
    )
    if not boxes and is_dq_grid:
        boxes = [(0.0, 0.0, 1.0, 1.0)]
    if not boxes:
        return None

    page_bbox = _map_sub_bbox_to_page(boxes[0], img.bbox)
    conf = round(
        min(0.86, max(0.58, 0.50 + 0.03 * max(ela_z - 5.0, 0.0) + 0.4 * dq_score)),
        4,
    )
    finding = FraudFinding(
        detector="visual_classical",
        tier=3,
        code="VISUAL_JPEG_DOUBLE_QUANTIZATION" if is_dq_grid else "VISUAL_ELA_ANOMALY",
        severity="medium",
        title=(
            "JPEG double-quantization / DCT block-grid anomaly"
            if is_dq_grid
            else "Localized native JPEG compression anomaly"
        ),
        detail=(
            f"Page {page_num} native JPEG exhibits compression/DCT inconsistency "
            f"(ela_z={ela_z:.1f}, dq={dq_score:.2f}, grid_z={grid_z:.1f}, "
            f"q_table={q_profile.get('profile', 'unknown')})."
        ),
        page=page_num,
        bbox=page_bbox,
        signal_class="corroborating",
        signal_family="visual_classical",
        confidence=conf,
        evidence_data={
            "kind": "jpeg_forensics",
            "q_table_profile": q_profile,
            "ela_peak_z": round(ela_z, 3),
            "dq_score": round(dq_score, 3),
            "grid_mismatch_z": round(grid_z, 3),
            "xobject_name": img.name,
        },
    )
    return finding, anom_map


def _evaluate_jpeg_targets(
    document: NormalizedDocument,
    page_num: int,
    page_rgb: np.ndarray,
) -> tuple[list[FraudFinding], np.ndarray]:
    """Run JPEG-native ELA + 8x8 DCT DQ/BAG checks strictly on native JPEG / PDF JPEG XObjects."""
    h, w = page_rgb.shape[:2]
    jpeg_heatmap = np.zeros((h, w), dtype=np.float32)
    findings: list[FraudFinding] = []

    jpeg_targets: list[EmbeddedImageInfo] = [
        img
        for img in document.embedded_images
        if img.page == page_num and img.mime_type.lower() in _JPEG_MIMES and len(img.raw_bytes) > 0
    ]

    # Never run JPEG ELA/DCT on rasterized vector PDFs or PNGs with zero native JPEG streams.
    if not jpeg_targets:
        return findings, jpeg_heatmap

    for img in jpeg_targets:
        result = _evaluate_single_jpeg_target(img, document.pdf_text_blocks, page_num)
        if result is None:
            continue
        finding, anom_map = result
        findings.append(finding)
        jpeg_heatmap = _project_anomaly_onto_heatmap(jpeg_heatmap, anom_map, img.bbox)

    return findings, jpeg_heatmap


def _evaluate_noise_consistency(
    rgb: np.ndarray,
    exclude_mask: np.ndarray,
    page_num: int,
) -> tuple[FraudFinding | None, np.ndarray]:
    noise_map, noise_z = _compute_text_masked_noise_map(rgb, exclude_mask)
    if noise_z < 8.0:
        return None, noise_map
    noise_boxes = contours_to_normalized_bboxes(
        (noise_map >= 0.60).astype(np.uint8) * 255,
        min_area=256,
        limit=3,
    )
    if not noise_boxes:
        return None, noise_map

    conf = round(min(0.84, 0.55 + 0.025 * (noise_z - 8.0)), 4)
    finding = FraudFinding(
        detector="visual_classical",
        tier=3,
        code="VISUAL_NOISE_INCONSISTENCY",
        severity="medium",
        title="Local background noise-floor inconsistency",
        detail=(
            f"Page {page_num} exhibits localized text-masked Haar-HH/SRM noise "
            f"divergence (z={noise_z:.1f})."
        ),
        page=page_num,
        bbox=noise_boxes[0],
        signal_class="corroborating",
        signal_family="visual_classical",
        confidence=conf,
        evidence_data={
            "kind": "noise_consistency",
            "peak_z": round(noise_z, 3),
        },
    )
    return finding, noise_map


def _evaluate_copy_move(
    rgb: np.ndarray,
    text_blocks: Sequence[PdfTextBlock],
    page_num: int,
) -> tuple[FraudFinding | None, np.ndarray]:
    clone_count, mean_zncc, supported, clone_boxes, clone_mask = _detect_copy_move_sift_akaze(
        rgb,
        text_blocks=text_blocks,
        page_num=page_num,
    )
    if not clone_boxes:
        return None, clone_mask

    conf = round(min(0.92, 0.72 + 0.01 * min(clone_count, 20)), 4)
    finding = FraudFinding(
        detector="visual_classical",
        tier=3,
        code="VISUAL_COPY_MOVE_CLONE",
        severity="high" if supported else "low",
        title="Cloned visual region detected (copy-move)"
        if supported
        else "Narrow visual repetition",
        detail=(
            f"SIFT/AKAZE found {clone_count} translated keypoint pairs with dense-ZNCC support "
            f"(mean_zncc={mean_zncc:.3f})."
        ),
        page=page_num,
        bbox=clone_boxes[0],
        signal_class="corroborating" if supported else "contextual",
        signal_family="visual_classical",
        confidence=conf if supported else 0.30,
        evidence_data={
            "kind": "copy_move",
            "verified_pairs": clone_count,
            "mean_zncc": round(mean_zncc, 4),
            "two_dimensional_support": supported,
            "bboxes": [list(b) for b in clone_boxes],
        },
    )
    return finding, clone_mask


def _evaluate_screen_replay_finding(rgb: np.ndarray, page_num: int) -> FraudFinding | None:
    moire_z, glare_ratio, moire_hit = _detect_screen_replay_moire(rgb)
    if not moire_hit:
        return None
    conf = round(min(0.88, 0.65 + 0.03 * max(moire_z - 6.5, 0.0)), 4)
    return FraudFinding(
        detector="visual_classical",
        tier=3,
        code="KYC_SCREEN_REPLAY_MOIRE",
        severity="high",
        title="Screen-replay Moire interference detected",
        detail=(
            f"Page {page_num} notched 2D FFT detected off-axis periodic Moire "
            f"peaks (peak_z={moire_z:.1f}, glare_ratio={glare_ratio:.3f})."
        ),
        page=page_num,
        bbox=(0.0, 0.0, 1.0, 1.0),
        signal_class="corroborating",
        signal_family="kyc_spoof",
        confidence=conf,
        evidence_data={
            "kind": "kyc_moire",
            "moire_peak_z": round(moire_z, 3),
            "glare_ratio": round(glare_ratio, 4),
        },
    )


def _combine_page_heatmaps(h: int, w: int, maps: Sequence[np.ndarray]) -> np.ndarray:
    aligned = [m if m.shape == (h, w) else np.zeros((h, w), dtype=np.float32) for m in maps]
    return np.maximum.reduce(aligned)


def _analyze_single_page(
    document: NormalizedDocument,
    page_num: int,
    rgb: np.ndarray,
    *,
    run_kyc_moire: bool,
) -> tuple[list[FraudFinding], np.ndarray]:
    h, w = rgb.shape[:2]
    exclude_mask = _build_ink_and_text_mask(rgb, document.pdf_text_blocks, page_num)

    # 1. JPEG-native Q-table, 8x8 DCT block-grid alignment, and DQ check.
    jpeg_findings, jpeg_map = _evaluate_jpeg_targets(document, page_num, rgb)
    page_findings = list(jpeg_findings)

    # 2. Text-masked Haar-HH + SRM residual noise consistency.
    noise_finding, noise_map = _evaluate_noise_consistency(rgb, exclude_mask, page_num)
    if noise_finding is not None:
        page_findings.append(noise_finding)

    # 3. SIFT + AKAZE copy-move with dense ZNCC verification.
    clone_finding, clone_mask = _evaluate_copy_move(rgb, document.pdf_text_blocks, page_num)
    if clone_finding is not None:
        page_findings.append(clone_finding)

    # 4. Notched 2D FFT Moire & specular glare screen-replay check.
    if run_kyc_moire:
        moire_finding = _evaluate_screen_replay_finding(rgb, page_num)
        if moire_finding is not None:
            page_findings.append(moire_finding)

    combined = _combine_page_heatmaps(h, w, (jpeg_map, noise_map, clone_mask))
    return page_findings, combined


def _analyze_normalized_document(
    document: NormalizedDocument,
    *,
    max_pages: int = 5,
    enable_mobile_kyc_spoof: bool | None = None,
) -> DetectorResult:
    findings: list[FraudFinding] = []
    evidence: list[tuple[int, GeneratedEvidence]] = []

    pages = document.pages_rgb[:max_pages]
    run_kyc_moire = enable_mobile_kyc_spoof
    if run_kyc_moire is None:
        run_kyc_moire = not document.is_pdf and document.mime_type.lower() in _PHOTO_MIMES

    for page_num, rgb in enumerate(pages, start=1):
        page_findings, combined = _analyze_single_page(
            document,
            page_num,
            rgb,
            run_kyc_moire=run_kyc_moire,
        )
        if not page_findings:
            continue

        artifact_idx = len(findings)
        findings.extend(page_findings)
        evidence.append(
            (
                artifact_idx,
                GeneratedEvidence(
                    kind="forensic_heatmap",
                    mime_type="image/png",
                    data=render_heatmap_overlay(rgb, combined),
                    file_name=f"classical-heatmap-p{page_num}.png",
                ),
            )
        )

    return DetectorResult(findings=findings, evidence=evidence)


def analyze_visual_classical_bytes(
    artifact_or_data: ArtifactRef | bytes,
    data_or_mime: bytes | str,
    *,
    max_pages: int = 5,
    enable_mobile_kyc_spoof: bool | None = None,
) -> DetectorResult:
    """Backward-compatible wrapper accepting ``(artifact, data)`` or ``(data, mime_type)``."""
    if isinstance(artifact_or_data, ArtifactRef):
        if not isinstance(data_or_mime, bytes):
            raise TypeError("Expected bytes as second argument when passing ArtifactRef.")
        doc = normalize_document(artifact_or_data, data_or_mime, max_pages=max_pages, dpi=150)
    else:
        if not isinstance(data_or_mime, str):
            raise TypeError("Expected mime_type str as second argument when passing raw bytes.")
        ref = ArtifactRef(
            artifact_id="art-inline",
            module="fraud",
            kind="source_document",
            storage_key="inline",
            sha256=hashlib.sha256(artifact_or_data).hexdigest(),
            mime_type=data_or_mime,
            byte_size=len(artifact_or_data),
        )
        doc = normalize_document(ref, artifact_or_data, max_pages=max_pages, dpi=150)

    return _analyze_normalized_document(
        doc,
        max_pages=max_pages,
        enable_mobile_kyc_spoof=enable_mobile_kyc_spoof,
    )


@overload
def analyze_visual_classical(
    document: NormalizedDocument,
    *,
    max_pages: int = 5,
    enable_mobile_kyc_spoof: bool | None = None,
) -> DetectorResult: ...


@overload
def analyze_visual_classical(
    document: bytes,
    mime_type: str,
    *,
    max_pages: int = 5,
    enable_mobile_kyc_spoof: bool | None = None,
) -> DetectorResult: ...


def analyze_visual_classical(
    document: NormalizedDocument | bytes,
    mime_type: str | None = None,
    *,
    max_pages: int = 5,
    enable_mobile_kyc_spoof: bool | None = None,
) -> DetectorResult:
    """Run classical visual forensics. With no policy override, check photos for screen replay."""
    if isinstance(document, NormalizedDocument):
        return _analyze_normalized_document(
            document,
            max_pages=max_pages,
            enable_mobile_kyc_spoof=enable_mobile_kyc_spoof,
        )
    if mime_type is None:
        raise TypeError("mime_type is required when passing raw bytes to analyze_visual_classical.")
    return analyze_visual_classical_bytes(
        document,
        mime_type,
        max_pages=max_pages,
        enable_mobile_kyc_spoof=enable_mobile_kyc_spoof,
    )
