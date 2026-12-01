"""Tier-3 lean classical visual forensics (native JPEG ELA + ZNCC-verified copy-move).

Implements two bounded, low-FPR zero-weight visual forensic checks:
1. Text- and ink-edge-masked native JPEG Error Level Analysis (ELA), gated strictly to
   native JPEG uploads and embedded PDF JPEG XObjects (never rasterized vector PDFs).
2. SIFT + AKAZE/ORB copy-move clone detection with dense ZNCC (>= 0.85 over >= 24x24 px)
   verification and 2D oriented-rectangle spatial support.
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
_CLONE_CELL_SIZE = 8

# Standard Annex-K IJG baseline luminance quantization table.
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

type _ClonePair = tuple[tuple[float, float], tuple[float, float], float]


def _ijg_scaled_table(quality: int) -> np.ndarray:
    q = max(1, min(100, quality))
    scale = 5000.0 / q if q < 50 else 200.0 - 2.0 * q
    return np.clip(np.floor((_IJG_BASE_LUMA * scale + 50.0) / 100.0), 1.0, 255.0)


def _fingerprint_q_table(
    quant_tables: dict[int, tuple[int, ...]] | None,
) -> dict[str, Any]:
    """Estimate JPEG quality and identify standard IJG vs custom Q-tables."""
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
    return {
        "available": True,
        "estimated_quality": best_q,
        "ijg_mae": round(best_mae, 3),
        "is_standard_ijg": is_standard_ijg,
        "profile": f"ijg_q{best_q}" if is_standard_ijg else "custom_non_ijg",
    }


def _build_ink_and_text_mask(
    rgb: np.ndarray,
    text_blocks: Sequence[PdfTextBlock],
    page_num: int,
) -> np.ndarray:
    """Exclude PDF text blocks, dark ink, and crisp vector edges from ELA statistics."""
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
    morph_grad = cv2.morphologyEx(gray, cv2.MORPH_GRADIENT, np.ones((3, 3), dtype=np.uint8))
    edge_mask = morph_grad > 18

    if float(np.median(gray)) > 175.0:
        combined_u8 = ((edge_mask | (gray < 150)).astype(np.uint8)) * 255
    else:
        combined_u8 = (edge_mask.astype(np.uint8)) * 255

    dilated = cv2.dilate(combined_u8, np.ones((5, 5), dtype=np.uint8), iterations=1) > 0
    return mask | dilated


def _analyze_native_jpeg_ela(
    jpeg_bytes: bytes,
    quant_tables: dict[int, tuple[int, ...]] | None,
    *,
    text_blocks: Sequence[PdfTextBlock],
    page_num: int,
) -> tuple[np.ndarray, float, dict[str, Any]]:
    """Run text-masked Error Level Analysis strictly on native JPEG streams."""
    with Image.open(io.BytesIO(jpeg_bytes)) as pil_img:
        if quant_tables is None:
            raw_q = getattr(pil_img, "quantization", None)
            if isinstance(raw_q, dict) and raw_q:
                quant_tables = {int(k): tuple(int(v) for v in vals) for k, vals in raw_q.items()}
        rgb = np.asarray(pil_img.convert("RGB"), dtype=np.uint8)

    h, w = rgb.shape[:2]
    q_profile = _fingerprint_q_table(quant_tables)
    if h < 48 or w < 48:
        return np.zeros((h, w), dtype=np.float32), 0.0, q_profile

    exclude_mask = _build_ink_and_text_mask(rgb, text_blocks, page_num)
    recomp_q = int(q_profile.get("estimated_quality", 90)) if q_profile.get("available") else 90
    recomp_q = max(75, min(95, recomp_q))

    buf = io.BytesIO()
    Image.fromarray(rgb).save(buf, format="JPEG", quality=recomp_q)
    buf.seek(0)
    with Image.open(buf) as recomp_img:
        recompressed = np.asarray(recomp_img.convert("RGB"), dtype=np.float32)
    diff = np.abs(rgb.astype(np.float32) - recompressed).mean(axis=2)

    unmasked_diff = diff[~exclude_mask]
    if unmasked_diff.size < 256 or float(unmasked_diff.max()) <= 1.5:
        return np.zeros((h, w), dtype=np.float32), 0.0, q_profile

    med = float(np.median(unmasked_diff))
    mad = max(float(np.median(np.abs(unmasked_diff - med))), 0.45)
    z_pixels = np.where(exclude_mask, 0.0, np.maximum(0.0, (diff - med) / (1.4826 * mad)))
    ela_peak_z = float(np.percentile(z_pixels[~exclude_mask], 99.8))
    ela_map = np.clip((z_pixels - 3.0) / 7.0, 0.0, 1.0).astype(np.float32)
    return ela_map, ela_peak_z, q_profile


def _dense_zncc(patch_a: np.ndarray, patch_b: np.ndarray) -> float:
    """Compute dense Zero-Mean Normalized Cross-Correlation with 2D-texture guard."""
    if patch_a.shape != patch_b.shape or patch_a.shape[0] < 24 or patch_a.shape[1] < 24:
        return 0.0
    a = patch_a.astype(np.float32)
    b = patch_b.astype(np.float32)
    if float(np.std(a)) < 12.0 or float(np.std(b)) < 12.0:
        return 0.0

    # Reject 1D lines, table borders, and margin rules.
    if float(np.std(np.diff(a, axis=1))) < 4.0 or float(np.std(np.diff(a, axis=0))) < 4.0:
        return 0.0

    # Reject sparse crisp typography / checkboxes on bright paper.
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
) -> tuple[tuple[int, int], _ClonePair] | None:
    h, w = gray.shape
    if _both_in_pdf_text_mask(p1, p2, h, w, pdf_text_mask):
        return None
    if _is_header_footer_repeat(p1, p2, h, margin_y):
        return None

    patch1 = _extract_patch(gray, p1[0], p1[1], patch_half)
    patch2 = _extract_patch(gray, p2[0], p2[1], patch_half)
    if patch1 is None or patch2 is None:
        return None

    corr = _dense_zncc(patch1, patch2)
    if corr < zncc_threshold:
        return None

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
) -> dict[tuple[int, int], list[_ClonePair]]:
    margin_y = 0.06 * gray.shape[0]
    buckets: dict[tuple[int, int], list[_ClonePair]] = {}

    for group in matches:
        valid_candidates = _extract_valid_clone_candidates(keypoints, group, max_distance)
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
    all_buckets: dict[tuple[int, int], list[_ClonePair]],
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


def _largest_supported_clone_region(pairs: list[_ClonePair], min_side: float) -> list[_ClonePair]:
    """Find a connected group of correspondences with 2D spatial extent in both regions."""
    if len(pairs) < 6:
        return []

    source = np.array([p1 for p1, _p2, _corr in pairs], dtype=np.float32)
    target = np.array([p2 for _p1, p2, _corr in pairs], dtype=np.float32)
    cells = (source // _CLONE_CELL_SIZE).astype(np.int32)
    x_cells, y_cells = (cells - cells.min(axis=0)).T
    grid = np.zeros((int(y_cells.max()) + 1, int(x_cells.max()) + 1), dtype=np.uint8)
    grid[y_cells, x_cells] = 1
    _, labels = cv2.connectedComponents(cv2.dilate(grid, np.ones((3, 3), dtype=np.uint8)))
    membership = labels[y_cells, x_cells]
    best: list[_ClonePair] = []
    for label in np.unique(membership):
        indices = np.flatnonzero(membership == label)
        if len(indices) < 6 or len(indices) <= len(best):
            continue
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


def _render_clone_mask(h: int, w: int, pairs: Sequence[_ClonePair]) -> np.ndarray:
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
    """Detect copy-move cloning via SIFT + AKAZE/ORB verified by dense ZNCC >= 0.85."""
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    h, w = gray.shape
    empty_mask = np.zeros((h, w), dtype=np.float32)
    if h < 64 or w < 64:
        return 0, 0.0, False, [], empty_mask

    pdf_text_mask = _build_pdf_text_mask(h, w, text_blocks, page_num) if text_blocks else None
    all_buckets: dict[tuple[int, int], list[_ClonePair]] = {}

    _merge_keypoint_clone_buckets(
        gray,
        cv2.SIFT.create(nfeatures=1500),
        cv2.NORM_L2,
        140.0,
        pdf_text_mask,
        all_buckets,
    )

    if max((len(v) for v in all_buckets.values()), default=0) < 6:
        secondary, sec_max_dist = _create_secondary_copy_move_detector()
        _merge_keypoint_clone_buckets(
            gray,
            secondary,
            cv2.NORM_HAMMING,
            sec_max_dist,
            pdf_text_mask,
            all_buckets,
        )

    best_pairs, supported = _select_best_clone_bucket(all_buckets, max(12.0, 0.025 * min(h, w)))
    if len(best_pairs) < 6:
        return len(best_pairs), 0.0, False, [], empty_mask

    pts1 = np.array([p[0] for p in best_pairs], dtype=np.float32)
    span = float(np.hypot(float(np.ptp(pts1[:, 0])), float(np.ptp(pts1[:, 1]))))
    if span < 12.0:
        return len(best_pairs), 0.0, False, [], empty_mask

    mean_zncc = float(np.mean([p[2] for p in best_pairs]))
    binary = _render_clone_mask(h, w, best_pairs)
    boxes = contours_to_normalized_bboxes(binary, min_area=576, limit=6)
    return len(best_pairs), mean_zncc, supported, boxes, (binary > 0).astype(np.float32)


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
        ela_map, ela_z, q_profile = _analyze_native_jpeg_ela(
            img.raw_bytes,
            img.quantization_tables,
            text_blocks=text_blocks,
            page_num=page_num,
        )
    except Exception as exc:
        log.debug("jpeg_forensics_skipped", page=page_num, xobject=img.name, error=repr(exc))
        return None

    if ela_z < 8.5:
        return None

    boxes = contours_to_normalized_bboxes(
        (ela_map >= 0.55).astype(np.uint8) * 255,
        min_area=120,
        limit=3,
    )
    if not boxes:
        return None

    page_bbox = _map_sub_bbox_to_page(boxes[0], img.bbox)
    conf = round(min(0.86, max(0.58, 0.50 + 0.03 * max(ela_z - 5.0, 0.0))), 4)
    finding = FraudFinding(
        detector="visual_classical",
        tier=3,
        code="VISUAL_ELA_ANOMALY",
        severity="medium",
        title="Localized native JPEG compression anomaly",
        detail=(
            f"Page {page_num} native JPEG exhibits localized ELA divergence "
            f"(ela_z={ela_z:.1f}, q_table={q_profile.get('profile', 'unknown')})."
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
            "xobject_name": img.name,
        },
    )
    return finding, ela_map


def _evaluate_jpeg_targets(
    document: NormalizedDocument,
    page_num: int,
    page_rgb: np.ndarray,
) -> tuple[list[FraudFinding], np.ndarray]:
    h, w = page_rgb.shape[:2]
    jpeg_heatmap = np.zeros((h, w), dtype=np.float32)
    findings: list[FraudFinding] = []

    jpeg_targets: list[EmbeddedImageInfo] = [
        img
        for img in document.embedded_images
        if img.page == page_num and img.mime_type.lower() in _JPEG_MIMES and len(img.raw_bytes) > 0
    ]
    for img in jpeg_targets:
        result = _evaluate_single_jpeg_target(img, document.pdf_text_blocks, page_num)
        if result is None:
            continue
        finding, ela_map = result
        findings.append(finding)
        jpeg_heatmap = _project_anomaly_onto_heatmap(jpeg_heatmap, ela_map, img.bbox)

    return findings, jpeg_heatmap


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


def _analyze_normalized_document(
    document: NormalizedDocument,
    *,
    max_pages: int = 5,
) -> DetectorResult:
    findings: list[FraudFinding] = []
    evidence: list[tuple[int, GeneratedEvidence]] = []

    for page_num, rgb in enumerate(document.pages_rgb[:max_pages], start=1):
        h, w = rgb.shape[:2]
        jpeg_findings, jpeg_map = _evaluate_jpeg_targets(document, page_num, rgb)
        page_findings = list(jpeg_findings)

        clone_finding, clone_mask = _evaluate_copy_move(rgb, document.pdf_text_blocks, page_num)
        if clone_finding is not None:
            page_findings.append(clone_finding)

        if not page_findings:
            continue

        combined = np.maximum(
            jpeg_map if jpeg_map.shape == (h, w) else np.zeros((h, w), dtype=np.float32),
            clone_mask if clone_mask.shape == (h, w) else np.zeros((h, w), dtype=np.float32),
        )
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

    return _analyze_normalized_document(doc, max_pages=max_pages)


@overload
def analyze_visual_classical(
    document: NormalizedDocument,
    *,
    max_pages: int = 5,
) -> DetectorResult: ...


@overload
def analyze_visual_classical(
    document: bytes,
    mime_type: str,
    *,
    max_pages: int = 5,
) -> DetectorResult: ...


def analyze_visual_classical(
    document: NormalizedDocument | bytes,
    mime_type: str | None = None,
    *,
    max_pages: int = 5,
) -> DetectorResult:
    """Run lean classical visual forensics (native JPEG ELA + ZNCC-verified copy-move)."""
    if isinstance(document, NormalizedDocument):
        return _analyze_normalized_document(document, max_pages=max_pages)
    if mime_type is None:
        raise TypeError("mime_type is required when passing raw bytes to analyze_visual_classical.")
    return analyze_visual_classical_bytes(document, mime_type, max_pages=max_pages)
