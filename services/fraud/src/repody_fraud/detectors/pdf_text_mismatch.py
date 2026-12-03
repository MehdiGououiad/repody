"""Tier-1 PDF text-layer vs. visual-render mismatch detector (whiteout masks, raster patches, OCR diff)."""

from __future__ import annotations

import contextlib
import io
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pdfplumber
import pikepdf
import structlog
from rapidfuzz import fuzz

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.ingest import NormalizedDocument
from repody_fraud.detectors.render import render_pages_rgb

log = structlog.get_logger(__name__)

# Callable returning list of (text, confidence, normalized_bbox_or_none) for an RGB page image.
OcrRunner = Callable[
    [np.ndarray], list[tuple[str, float, tuple[float, float, float, float] | None]]
]

_HIGH_VALUE_TOKEN_RE = re.compile(
    r"(?:"
    r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}"  # IBAN
    r"|(?:[€$£¥]|EUR|USD|GBP|CHF)?\s*\d{1,3}(?:[.,\s]\d{3})*(?:[.,]\d{2})\b"  # decimal currency amount
    r"|\b\d{4,}\b"  # 4+ digit numeric value
    r")"
)
_DIGIT_ONLY_RE = re.compile(r"\d+")
_TEXT_SHOW_OPS = frozenset({"Tj", "'", '"', "TJ"})
_FILL_PAINT_OPS = frozenset({"f", "F", "f*", "B", "B*", "b", "b*"})
_FILL_COLOR_OPS = frozenset({"g", "rg", "k"})

_OCR_LOCK = threading.Lock()
_OCR_INITIALIZED = False
_OCR_INSTANCE: Any = None


@dataclass
class _ZOrderState:
    page_h: float
    text_first_idx: dict[str, int] = field(default_factory=dict)
    white_fill_indices: list[int] = field(default_factory=list)
    white_fill_bboxes: list[tuple[int, tuple[float, float, float, float]]] = field(
        default_factory=list
    )
    pending_path_points: list[tuple[float, float]] = field(default_factory=list)
    image_last_idx: dict[str, int] = field(default_factory=dict)
    tr3_snippets: set[str] = field(default_factory=set)
    fill_color_stack: list[tuple[float, ...]] = field(default_factory=lambda: [(0.0,)])
    cur_fill: tuple[float, ...] = (0.0,)
    tr_stack: list[int] = field(default_factory=lambda: [0])
    cur_tr: int = 0


@dataclass(frozen=True)
class _PageOverlayContext:
    page_num: int
    pw: float
    ph: float
    page_area: float
    visible_spans: list[dict[str, Any]]
    text_first_idx: dict[str, int]


def _get_rapidocr_instance() -> Any:
    """Lazily initialize ``RapidOCR`` once per process with bounded ORT arena/threads."""
    global _OCR_INITIALIZED, _OCR_INSTANCE
    if _OCR_INITIALIZED:
        return _OCR_INSTANCE
    with _OCR_LOCK:
        if _OCR_INITIALIZED:
            return _OCR_INSTANCE
        try:
            import cv2
            from rapidocr import RapidOCR

            cv2.setNumThreads(1)
            _OCR_INSTANCE = RapidOCR(
                params={
                    "EngineConfig.onnxruntime.enable_cpu_mem_arena": False,
                    "EngineConfig.onnxruntime.intra_op_num_threads": 1,
                    "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                }
            )
        except Exception:
            _OCR_INSTANCE = None
        finally:
            _OCR_INITIALIZED = True
    return _OCR_INSTANCE


def _normalize_ocr_box(
    raw_box: Any,
    width: int,
    height: int,
) -> tuple[float, float, float, float] | None:
    if width <= 0 or height <= 0:
        return None
    try:
        pts = np.asarray(raw_box, dtype=np.float32)
        xs = pts[:, 0]
        ys = pts[:, 1]
        return (
            round(float(np.clip(xs.min() / width, 0.0, 1.0)), 4),
            round(float(np.clip(ys.min() / height, 0.0, 1.0)), 4),
            round(float(np.clip(xs.max() / width, 0.0, 1.0)), 4),
            round(float(np.clip(ys.max() / height, 0.0, 1.0)), 4),
        )
    except Exception:
        return None


def _parse_ocr_item(
    idx: int,
    raw_text: Any,
    scores: Any,
    boxes: Any,
    width: int,
    height: int,
) -> tuple[str, float, tuple[float, float, float, float] | None] | None:
    text = str(raw_text or "").strip()
    if not text:
        return None
    conf = float(scores[idx]) if scores is not None and idx < len(scores) else 0.0
    bbox = (
        _normalize_ocr_box(boxes[idx], width, height)
        if boxes is not None and idx < len(boxes)
        else None
    )
    return (text, conf, bbox)


def _default_rapidocr_runner(
    page_rgb: np.ndarray,
) -> list[tuple[str, float, tuple[float, float, float, float] | None]]:
    """Run ``RapidOCR`` on an RGB numpy page image and return normalized OCR detections."""
    engine = _get_rapidocr_instance()
    if engine is None:
        return []
    try:
        output = engine(page_rgb)
    except Exception:
        return []

    txts = getattr(output, "txts", None) if output is not None else None
    if not txts:
        return []
    scores = getattr(output, "scores", None)
    boxes = getattr(output, "boxes", None)

    h, w = page_rgb.shape[:2]
    results: list[tuple[str, float, tuple[float, float, float, float] | None]] = []
    for idx, raw_text in enumerate(txts):
        item = _parse_ocr_item(idx, raw_text, scores, boxes, w, h)
        if item is not None:
            results.append(item)
    return results


def _clamp01(value: float) -> float:
    return round(min(1.0, max(0.0, value)), 4)


def _norm_bbox(
    x0: float,
    top: float,
    x1: float,
    bottom: float,
    page_w: float,
    page_h: float,
) -> tuple[float, float, float, float]:
    if page_w <= 0.0 or page_h <= 0.0:
        return (0.0, 0.0, 0.0, 0.0)
    nx1 = _clamp01(x0 / page_w)
    ny1 = _clamp01(top / page_h)
    nx2 = _clamp01(x1 / page_w)
    ny2 = _clamp01(bottom / page_h)
    if nx2 < nx1:
        nx1, nx2 = nx2, nx1
    if ny2 < ny1:
        ny1, ny2 = ny2, ny1
    return (nx1, ny1, nx2, ny2)


def _is_white_fill(color: Any) -> bool:
    if color is None:
        return False
    if isinstance(color, (int, float)):
        return float(color) >= 0.96
    if isinstance(color, (list, tuple)):
        vals = [float(v) for v in color if isinstance(v, (int, float))]
        if len(vals) == 1:
            return vals[0] >= 0.96
        if len(vals) == 3:
            return all(v >= 0.96 for v in vals)
        if len(vals) == 4:
            return all(v <= 0.04 for v in vals)
    return False


def _bbox_overlap_ratio(
    inner: tuple[float, float, float, float],
    outer: tuple[float, float, float, float],
) -> float:
    """Return fraction of ``inner`` area covered by ``outer``."""
    ix1 = max(inner[0], outer[0])
    iy1 = max(inner[1], outer[1])
    ix2 = min(inner[2], outer[2])
    iy2 = min(inner[3], outer[3])
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    inter_area = (ix2 - ix1) * (iy2 - iy1)
    inner_area = max(1e-9, (inner[2] - inner[0]) * (inner[3] - inner[1]))
    return inter_area / inner_area


def _bbox_iou(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> float:
    ix1 = max(a[0], b[0])
    iy1 = max(a[1], b[1])
    ix2 = min(a[2], b[2])
    iy2 = min(a[3], b[3])
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    inter = (ix2 - ix1) * (iy2 - iy1)
    area_a = max(1e-9, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(1e-9, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / max(1e-9, area_a + area_b - inter)


def _pop_graphics_state(state: _ZOrderState) -> None:
    if len(state.fill_color_stack) > 1:
        state.cur_fill = state.fill_color_stack.pop()
    if len(state.tr_stack) > 1:
        state.cur_tr = state.tr_stack.pop()


def _parse_fill_color(
    op: str,
    operands: Any,
    fallback: tuple[float, ...],
) -> tuple[float, ...]:
    arity = {"g": 1, "rg": 3, "k": 4}.get(op, 0)
    if arity == 0 or len(operands) < arity:
        return fallback
    with contextlib.suppress(TypeError, ValueError):
        return tuple(float(operands[i]) for i in range(arity))
    return fallback


def _extract_text_op_string(op: str, operands: Any) -> str:
    if not operands:
        return ""
    if op == "TJ":
        arr = operands[0]
        if not isinstance(arr, pikepdf.Array):
            return ""
        return "".join(str(x) for x in arr if isinstance(x, pikepdf.String)).strip()
    return str(operands[-1]).strip()


def _record_text_tokens(txt: str, seq_idx: int, state: _ZOrderState) -> None:
    if not txt:
        return
    tokens = txt.split()
    if state.cur_tr == 3:
        state.tr3_snippets.add(txt)
        state.tr3_snippets.update(tokens)
        return
    state.text_first_idx.setdefault(txt, seq_idx)
    for tok in tokens:
        state.text_first_idx.setdefault(tok, seq_idx)


def _record_path_geometry(op: str, operands: Any, state: _ZOrderState) -> None:
    if op == "re" and len(operands) >= 4:
        with contextlib.suppress(TypeError, ValueError):
            x, y, w, h = (float(operands[i]) for i in range(4))
            state.pending_path_points.extend([(x, y), (x + w, y + h)])
    elif op in ("m", "l") and len(operands) >= 2:
        with contextlib.suppress(TypeError, ValueError):
            state.pending_path_points.append((float(operands[0]), float(operands[1])))


def _flush_white_fill_bbox(seq_idx: int, state: _ZOrderState) -> None:
    if not state.pending_path_points:
        return
    xs = [pt[0] for pt in state.pending_path_points]
    ys = [pt[1] for pt in state.pending_path_points]
    state.pending_path_points.clear()
    x0, x1 = min(xs), max(xs)
    y0_pdf, y1_pdf = min(ys), max(ys)
    if x1 <= x0 or y1_pdf <= y0_pdf:
        return
    top = state.page_h - y1_pdf
    bot = state.page_h - y0_pdf
    state.white_fill_bboxes.append((seq_idx, (x0, top, x1, bot)))


def _process_z_order_instruction(
    seq_idx: int,
    operands: Any,
    operator: Any,
    state: _ZOrderState,
) -> None:
    op = str(operator)
    if op == "q":
        state.fill_color_stack.append(state.cur_fill)
        state.tr_stack.append(state.cur_tr)
    elif op == "Q":
        _pop_graphics_state(state)
    elif op in _FILL_COLOR_OPS:
        state.cur_fill = _parse_fill_color(op, operands, state.cur_fill)
    elif op == "Tr" and operands:
        with contextlib.suppress(TypeError, ValueError):
            state.cur_tr = int(operands[0])
    elif op in _TEXT_SHOW_OPS:
        _record_text_tokens(_extract_text_op_string(op, operands), seq_idx, state)
    elif op in ("re", "m", "l"):
        _record_path_geometry(op, operands, state)
    elif op in _FILL_PAINT_OPS:
        if _is_white_fill(state.cur_fill):
            state.white_fill_indices.append(seq_idx)
            _flush_white_fill_bbox(seq_idx, state)
        else:
            state.pending_path_points.clear()
    elif op in ("S", "s", "n"):
        state.pending_path_points.clear()
    elif op == "Do" and operands:
        img_name = str(operands[0]).lstrip("/")
        if img_name:
            state.image_last_idx[img_name] = seq_idx


def _extract_z_order_events(
    pike_page: pikepdf.Page,
    *,
    page_h: float,
) -> tuple[
    dict[str, int],
    list[int],
    list[tuple[int, tuple[float, float, float, float]]],
    dict[str, int],
    set[str],
]:
    """Parse content-stream operator order for text, white fills, and XObject ``Do`` calls."""
    state = _ZOrderState(page_h=page_h)
    try:
        instructions = pikepdf.parse_content_stream(pike_page)
    except Exception:
        return (
            state.text_first_idx,
            state.white_fill_indices,
            state.white_fill_bboxes,
            state.image_last_idx,
            state.tr3_snippets,
        )

    for seq_idx, (operands, operator) in enumerate(instructions):
        _process_z_order_instruction(seq_idx, operands, operator, state)

    return (
        state.text_first_idx,
        state.white_fill_indices,
        state.white_fill_bboxes,
        state.image_last_idx,
        state.tr3_snippets,
    )


def _group_words_with_bboxes(
    plumber_page: Any,
    page_w: float,
    page_h: float,
) -> list[dict[str, Any]]:
    """Extract word spans with raw point coords and normalized bboxes."""
    words = plumber_page.extract_words(keep_blank_chars=False, use_text_flow=False) or []
    spans: list[dict[str, Any]] = []
    for w in words:
        text = str(w.get("text") or "").strip()
        if not text:
            continue
        x0 = float(w.get("x0") or 0.0)
        top = float(w.get("top") or 0.0)
        x1 = float(w.get("x1") or x0)
        bot = float(w.get("bottom") or top)
        if x1 <= x0 or bot <= top:
            continue
        spans.append(
            {
                "text": text,
                "raw_bbox": (x0, top, x1, bot),
                "norm_bbox": _norm_bbox(x0, top, x1, bot, page_w, page_h),
            }
        )
    return spans


def _word_paint_index(word_text: str, text_first_idx: dict[str, int]) -> int | None:
    if word_text in text_first_idx:
        return text_first_idx[word_text]
    for snippet, idx in text_first_idx.items():
        if word_text in snippet:
            return idx
    return None


def _normalize_digits(text: str) -> str:
    return "".join(_DIGIT_ONLY_RE.findall(text))


def _find_overlapping_ocr(
    pdf_bbox: tuple[float, float, float, float],
    ocr_items: list[tuple[str, float, tuple[float, float, float, float] | None]],
) -> list[tuple[str, float, tuple[float, float, float, float]]]:
    overlapping: list[tuple[str, float, tuple[float, float, float, float]]] = []
    for ocr_txt, conf, ocr_bbox in ocr_items:
        if ocr_bbox is None or conf < 0.75:
            continue
        iou = _bbox_iou(pdf_bbox, ocr_bbox)
        cover = _bbox_overlap_ratio(pdf_bbox, ocr_bbox)
        rev_cover = _bbox_overlap_ratio(ocr_bbox, pdf_bbox)
        if max(iou, cover, rev_cover) >= 0.30:
            overlapping.append((ocr_txt, conf, ocr_bbox))
    return overlapping


def _build_ocr_contradiction_finding(
    page_num: int,
    pdf_text: str,
    pdf_bbox: tuple[float, float, float, float],
    pdf_digits: str,
    overlapping_ocr: list[tuple[str, float, tuple[float, float, float, float]]],
    *,
    opaque_overlay_detected: bool,
) -> FraudFinding | None:
    combined_ocr_text = " ".join(item[0] for item in overlapping_ocr)
    combined_ocr_digits = _normalize_digits(combined_ocr_text)
    if (
        len(combined_ocr_digits) < 3
        or pdf_digits in combined_ocr_digits
        or combined_ocr_digits in pdf_digits
    ):
        return None

    max_conf = max(item[1] for item in overlapping_ocr)
    sim = round(fuzz.ratio(pdf_digits, combined_ocr_digits) / 100.0, 3)
    return FraudFinding(
        detector="pdf_text_mismatch",
        tier=1,
        code="PDF_TEXT_OCR_WHITEOUT_MISMATCH",
        severity="high",
        signal_class="corroborating",
        signal_family="pdf_text_mismatch",
        confidence=0.82,
        title="Rendered OCR digits differ from underlying PDF text layer",
        detail=(
            f"Page {page_num} PDF text layer states {pdf_text!r} while rendered "
            f"pixels read {combined_ocr_text!r} (OCR conf={max_conf:.2f})."
        ),
        page=page_num,
        bbox=pdf_bbox,
        evidence_data={
            "kind": "text_ocr_mismatch",
            "pdf_text": pdf_text,
            "ocr_text": combined_ocr_text,
            "ocr_confidence": round(max_conf, 3),
            "digit_similarity": sim,
            "opaque_overlay_detected": opaque_overlay_detected,
            "page": page_num,
            "bbox": list(pdf_bbox),
        },
    )


def _build_obscured_ocr_finding(
    page_num: int,
    pdf_text: str,
    pdf_bbox: tuple[float, float, float, float],
    all_ocr_joined: str,
) -> FraudFinding:
    return FraudFinding(
        detector="pdf_text_mismatch",
        tier=1,
        code="PDF_TEXT_OCR_WHITEOUT_MISMATCH",
        severity="high",
        signal_class="corroborating",
        signal_family="pdf_text_mismatch",
        confidence=0.82,
        title="Hidden PDF numeric token obscured from rendered OCR text",
        detail=(
            f"Page {page_num} PDF text layer contains {pdf_text!r} under an opaque "
            f"overlay, but rendered OCR reads {all_ocr_joined[:80]!r}."
        ),
        page=page_num,
        bbox=pdf_bbox,
        evidence_data={
            "kind": "text_ocr_mismatch",
            "pdf_text": pdf_text,
            "ocr_text": all_ocr_joined[:120],
            "opaque_overlay_detected": True,
            "page": page_num,
            "bbox": list(pdf_bbox),
        },
    )


def _evaluate_span_against_ocr(
    span: dict[str, Any],
    *,
    page_num: int,
    ocr_items: list[tuple[str, float, tuple[float, float, float, float] | None]],
    overlaid_words: set[str],
    has_overlay_on_page: bool,
    all_ocr_digits: set[str],
    all_ocr_joined: str,
    all_ocr_joined_digits: str,
) -> FraudFinding | None:
    pdf_text = str(span["text"])
    if not _HIGH_VALUE_TOKEN_RE.search(pdf_text):
        return None
    pdf_digits = _normalize_digits(pdf_text)
    if len(pdf_digits) < 3:
        return None

    pdf_bbox: tuple[float, float, float, float] = span["norm_bbox"]
    is_overlaid = pdf_text in overlaid_words
    overlapping_ocr = _find_overlapping_ocr(pdf_bbox, ocr_items)

    if overlapping_ocr:
        return _build_ocr_contradiction_finding(
            page_num,
            pdf_text,
            pdf_bbox,
            pdf_digits,
            overlapping_ocr,
            opaque_overlay_detected=is_overlaid or has_overlay_on_page,
        )
    if is_overlaid and pdf_digits not in all_ocr_digits and pdf_digits not in all_ocr_joined_digits:
        # Overlaid hidden token completely absent from OCR output on that page.
        return _build_obscured_ocr_finding(page_num, pdf_text, pdf_bbox, all_ocr_joined)
    return None


def _compare_ocr_against_pdf_words(
    *,
    page_num: int,
    pdf_words: list[dict[str, Any]],
    ocr_items: list[tuple[str, float, tuple[float, float, float, float] | None]],
    overlaid_words: set[str],
    has_overlay_on_page: bool,
) -> list[FraudFinding]:
    """Cross-check PDF native numeric/currency/IBAN spans against rendered OCR detections."""
    if not ocr_items or not pdf_words:
        return []

    all_ocr_digits = {_normalize_digits(txt) for txt, conf, _b in ocr_items if conf >= 0.70}
    all_ocr_joined = " ".join(txt for txt, conf, _b in ocr_items if conf >= 0.65)
    all_ocr_joined_digits = _normalize_digits(all_ocr_joined)

    for span in pdf_words:
        finding = _evaluate_span_against_ocr(
            span,
            page_num=page_num,
            ocr_items=ocr_items,
            overlaid_words=overlaid_words,
            has_overlay_on_page=has_overlay_on_page,
            all_ocr_digits=all_ocr_digits,
            all_ocr_joined=all_ocr_joined,
            all_ocr_joined_digits=all_ocr_joined_digits,
        )
        if finding is not None:
            return [finding]

    return []


def _resolve_pdf_source(
    source: NormalizedDocument | bytes,
) -> tuple[bytes, list[np.ndarray]] | None:
    if isinstance(source, NormalizedDocument):
        if not source.is_pdf:
            return None
        raw_bytes = source.raw_bytes
        cached_pages_rgb = source.pages_rgb
    else:
        raw_bytes = source
        cached_pages_rgb = []

    if not raw_bytes or not raw_bytes.lstrip().startswith(b"%PDF-"):
        return None
    return raw_bytes, cached_pages_rgb


def _extract_non_background_bbox(
    item: dict[str, Any],
    page_area: float,
) -> tuple[float, float, float, float] | None:
    x0 = float(item.get("x0") or 0.0)
    top = float(item.get("top") or 0.0)
    x1 = float(item.get("x1") or 0.0)
    bot = float(item.get("bottom") or 0.0)
    area = max(0.0, (x1 - x0) * (bot - top))
    # Ignore full-page background fills/scans (>= 80% of page area).
    if area <= 0.0 or (area / page_area) >= 0.80:
        return None
    return (x0, top, x1, bot)


def _collect_white_shapes(
    plumber_page: Any,
    ctx: _PageOverlayContext,
) -> list[dict[str, Any]]:
    white_shapes: list[dict[str, Any]] = []
    for shape in [*(plumber_page.rects or []), *(plumber_page.curves or [])]:
        if not shape.get("fill") or not _is_white_fill(shape.get("non_stroking_color")):
            continue
        raw_bbox = _extract_non_background_bbox(shape, ctx.page_area)
        if raw_bbox is None:
            continue
        white_shapes.append(
            {
                "raw_bbox": raw_bbox,
                "norm_bbox": _norm_bbox(*raw_bbox, ctx.pw, ctx.ph),
            }
        )
    return white_shapes


def _shape_paint_index(
    shape_bbox: tuple[float, float, float, float],
    white_fill_bboxes: list[tuple[int, tuple[float, float, float, float]]],
    fallback_idx: int,
) -> int:
    """Resolve the paint index of a specific white shape rather than page-global max."""
    matched = [
        seq_idx
        for seq_idx, rect_bbox in white_fill_bboxes
        if _bbox_iou(shape_bbox, rect_bbox) >= 0.70
    ]
    if matched:
        return max(matched)
    return fallback_idx


def _find_whiteout_hits_for_shape(
    shape: dict[str, Any],
    ctx: _PageOverlayContext,
    shape_paint_idx: int,
    overlaid_words: set[str],
) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    for span in ctx.visible_spans:
        coverage = _bbox_overlap_ratio(span["raw_bbox"], shape["raw_bbox"])
        if coverage < 0.65:
            continue
        t_idx = _word_paint_index(span["text"], ctx.text_first_idx)
        # Confirm per-shape Z-order: this white shape was painted AFTER the covered text.
        if t_idx is not None and shape_paint_idx <= t_idx:
            continue
        overlaid_words.add(span["text"])
        hits.append(
            {
                "hidden_text": span["text"],
                "coverage": round(coverage, 3),
                "bbox": span["norm_bbox"],
            }
        )
    return hits


def _detect_whiteout_mask_finding(
    plumber_page: Any,
    ctx: _PageOverlayContext,
    white_fill_indices: list[int],
    white_fill_bboxes: list[tuple[int, tuple[float, float, float, float]]],
    overlaid_words: set[str],
) -> FraudFinding | None:
    if not white_fill_indices:
        return None
    fallback_idx = max(white_fill_indices)
    white_shapes = _collect_white_shapes(plumber_page, ctx)
    whiteout_hits: list[dict[str, Any]] = []
    for shape in white_shapes:
        shape_idx = _shape_paint_index(shape["raw_bbox"], white_fill_bboxes, fallback_idx)
        whiteout_hits.extend(_find_whiteout_hits_for_shape(shape, ctx, shape_idx, overlaid_words))

    if not whiteout_hits:
        return None
    primary = whiteout_hits[0]
    hidden_joined = " ".join(h["hidden_text"] for h in whiteout_hits[:8])
    return FraudFinding(
        detector="pdf_text_mismatch",
        tier=1,
        code="PDF_WHITEOUT_MASK_OVER_TEXT",
        # Corroborating, not hard: genuine documents trigger it (table fills drawn through a `cm`
        # transform, a company stamp over the signature line), so it never rejects on its own.
        severity="high",
        signal_class="corroborating",
        signal_family="pdf_text_mismatch",
        confidence=0.96,
        title="Opaque whiteout vector mask drawn over native PDF text",
        detail=(
            f"Page {ctx.page_num} draws a white-filled vector mask after and over "
            f"native PDF text ({hidden_joined[:80]!r})."
        ),
        page=ctx.page_num,
        bbox=primary["bbox"],
        evidence_data={
            "kind": "text_ocr_mismatch",
            "overlay_type": "whiteout_vector_mask",
            "pdf_text": hidden_joined[:120],
            "opaque_overlay_detected": True,
            "page": ctx.page_num,
            "bbox": list(primary["bbox"]),
            "covered_tokens": [h["hidden_text"] for h in whiteout_hits[:10]],
        },
    )


def _find_raster_hits_for_image(
    img_meta: dict[str, Any],
    ctx: _PageOverlayContext,
    image_last_idx: dict[str, int],
    overlaid_words: set[str],
) -> list[dict[str, Any]]:
    raw_bbox = _extract_non_background_bbox(img_meta, ctx.page_area)
    if raw_bbox is None:
        return []

    img_name = str(img_meta.get("name") or "").lstrip("/")
    img_paint_idx = image_last_idx.get(img_name)
    hits: list[dict[str, Any]] = []
    for span in ctx.visible_spans:
        coverage = _bbox_overlap_ratio(span["raw_bbox"], raw_bbox)
        if coverage < 0.60:
            continue
        t_idx = _word_paint_index(span["text"], ctx.text_first_idx)
        if img_paint_idx is not None and t_idx is not None and img_paint_idx <= t_idx:
            continue
        overlaid_words.add(span["text"])
        hits.append(
            {
                "hidden_text": span["text"],
                "image_name": img_name,
                "coverage": round(coverage, 3),
                "bbox": span["norm_bbox"],
            }
        )
    return hits


def _detect_raster_patch_finding(
    plumber_page: Any,
    ctx: _PageOverlayContext,
    image_last_idx: dict[str, int],
    overlaid_words: set[str],
) -> FraudFinding | None:
    raster_hits: list[dict[str, Any]] = []
    for img_meta in plumber_page.images or []:
        raster_hits.extend(
            _find_raster_hits_for_image(img_meta, ctx, image_last_idx, overlaid_words)
        )

    if not raster_hits:
        return None
    primary = raster_hits[0]
    hidden_joined = " ".join(h["hidden_text"] for h in raster_hits[:8])
    return FraudFinding(
        detector="pdf_text_mismatch",
        tier=1,
        code="PDF_RASTER_PATCH_OVER_TEXT",
        # Corroborating, not hard: genuine documents trigger it (table fills drawn through a `cm`
        # transform, a company stamp over the signature line), so it never rejects on its own.
        severity="high",
        signal_class="corroborating",
        signal_family="pdf_text_mismatch",
        confidence=0.95,
        title="Raster image XObject pasted over native PDF text",
        detail=(
            f"Page {ctx.page_num} places raster image '{primary['image_name']}' "
            f"directly over underlying PDF text ({hidden_joined[:80]!r})."
        ),
        page=ctx.page_num,
        bbox=primary["bbox"],
        evidence_data={
            "kind": "text_ocr_mismatch",
            "overlay_type": "raster_image_patch",
            "image_name": primary["image_name"],
            "pdf_text": hidden_joined[:120],
            "opaque_overlay_detected": True,
            "page": ctx.page_num,
            "bbox": list(primary["bbox"]),
            "covered_tokens": [h["hidden_text"] for h in raster_hits[:10]],
        },
    )


def _analyze_page_overlays(
    page_num: int,
    pike_page: pikepdf.Page,
    plumber_page: Any,
    *,
    enable_ocr_diff: bool,
    has_font_anomaly: bool,
    explicit_ocr_runner: bool = False,
) -> tuple[list[FraudFinding], tuple[int, list[dict[str, Any]], set[str], bool] | None]:
    pw = float(plumber_page.width or 0.0)
    ph = float(plumber_page.height or 0.0)
    spans = _group_words_with_bboxes(plumber_page, pw, ph)
    if not spans:
        return [], None

    text_first_idx, white_fill_indices, white_fill_bboxes, image_last_idx, tr3_snippets = (
        _extract_z_order_events(pike_page, page_h=ph)
    )
    visible_spans = [s for s in spans if s["text"] not in tr3_snippets]
    if not visible_spans:
        return [], None

    ctx = _PageOverlayContext(
        page_num=page_num,
        pw=pw,
        ph=ph,
        page_area=max(1.0, pw * ph),
        visible_spans=visible_spans,
        text_first_idx=text_first_idx,
    )
    overlaid_words: set[str] = set()
    page_findings: list[FraudFinding] = []

    whiteout = _detect_whiteout_mask_finding(
        plumber_page, ctx, white_fill_indices, white_fill_bboxes, overlaid_words
    )
    if whiteout is not None:
        page_findings.append(whiteout)

    raster = _detect_raster_patch_finding(plumber_page, ctx, image_last_idx, overlaid_words)
    if raster is not None:
        page_findings.append(raster)

    page_has_overlay = bool(page_findings)
    ocr_entry: tuple[int, list[dict[str, Any]], set[str], bool] | None = None
    # Gate RapidOCR strictly to pages with suspected overlays or font anomalies (or injected test runner)
    # so clean digital PDFs never pay the ONNX OCR memory and latency cost.
    if enable_ocr_diff and (page_has_overlay or has_font_anomaly or explicit_ocr_runner):
        ocr_entry = (page_num, visible_spans, overlaid_words, page_has_overlay)

    return page_findings, ocr_entry


def _run_selective_ocr_diff(
    raw_bytes: bytes,
    cached_pages_rgb: list[np.ndarray],
    pages_needing_ocr: list[tuple[int, list[dict[str, Any]], set[str], bool]],
    *,
    max_pages: int,
    ocr_runner: OcrRunner | None,
) -> list[FraudFinding]:
    runner = ocr_runner or _default_rapidocr_runner
    pages_rgb = cached_pages_rgb
    if not pages_rgb:
        try:
            pages_rgb = render_pages_rgb(
                raw_bytes,
                "application/pdf",
                max_pages=max_pages,
                dpi=150,
            )
        except Exception:
            return []

    findings: list[FraudFinding] = []
    for page_num, visible_spans, overlaid_words, page_has_overlay in pages_needing_ocr:
        if page_num - 1 >= len(pages_rgb):
            continue
        try:
            ocr_items = runner(pages_rgb[page_num - 1])
        except Exception as exc:
            log.debug("pdf_text_mismatch_ocr_failed", page=page_num, error=repr(exc))
            continue
        findings.extend(
            _compare_ocr_against_pdf_words(
                page_num=page_num,
                pdf_words=visible_spans,
                ocr_items=ocr_items,
                overlaid_words=overlaid_words,
                has_overlay_on_page=page_has_overlay,
            )
        )
    return findings


def analyze_pdf_text_mismatch(
    source: NormalizedDocument | bytes,
    *,
    max_pages: int = 10,
    enable_ocr_diff: bool = True,
    ocr_runner: OcrRunner | None = None,
    has_font_anomaly: bool = False,
) -> list[FraudFinding]:
    """Detect whiteout vector masks, raster patches over native text, and OCR vs PDF text diffs."""
    resolved = _resolve_pdf_source(source)
    if resolved is None:
        return []
    raw_bytes, cached_pages_rgb = resolved

    try:
        pike_pdf = pikepdf.open(io.BytesIO(raw_bytes))
    except Exception:
        return []

    findings: list[FraudFinding] = []
    pages_needing_ocr: list[tuple[int, list[dict[str, Any]], set[str], bool]] = []

    try:
        with pdfplumber.open(io.BytesIO(raw_bytes)) as plumber_pdf:
            count = min(len(pike_pdf.pages), len(plumber_pdf.pages), max_pages)
            for idx in range(count):
                page_findings, ocr_entry = _analyze_page_overlays(
                    idx + 1,
                    pike_pdf.pages[idx],
                    plumber_pdf.pages[idx],
                    enable_ocr_diff=enable_ocr_diff,
                    has_font_anomaly=has_font_anomaly,
                    explicit_ocr_runner=ocr_runner is not None,
                )
                findings.extend(page_findings)
                if ocr_entry is not None:
                    pages_needing_ocr.append(ocr_entry)
    except Exception:
        return findings
    finally:
        pike_pdf.close()

    # Selective OCR vs. PDF Text-Layer Diff (lazy RapidOCR or injected runner).
    if enable_ocr_diff and pages_needing_ocr:
        findings.extend(
            _run_selective_ocr_diff(
                raw_bytes,
                cached_pages_rgb,
                pages_needing_ocr,
                max_pages=max_pages,
                ocr_runner=ocr_runner,
            )
        )

    return findings
