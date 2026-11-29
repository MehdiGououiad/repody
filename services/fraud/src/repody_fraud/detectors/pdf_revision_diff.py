"""Tier-1 consecutive PDF revision visual (SSIM) + text-layer forensic diff detector."""

from __future__ import annotations

import difflib
import io
import re
from dataclasses import dataclass
from typing import Any, cast

import numpy as np
import pdfplumber
import pikepdf
from PIL import Image, ImageDraw
from skimage.metrics import structural_similarity

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.ingest import extract_pdf_revisions_safe
from repody_fraud.detectors.render import (
    contours_to_normalized_bboxes,
    encode_png,
    render_pages_rgb,
)
from repody_fraud.schemas.analyses import DetectorResult, GeneratedEvidence

_AMOUNT_OR_ID_TOKEN_RE = re.compile(
    r"(?:"
    r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}"  # IBAN
    r"|(?:[€$£¥]|EUR|USD|GBP|CHF)?\s*[+-]?\d{1,3}(?:[.,\s]\d{3})*(?:[.,]\d{2})\b"  # currency/decimal amount
    r"|\b\d{3,}\b"  # 3+ digit numeric token
    r")"
)
_SIGNATURE_DELTA_MARKERS = (b"/ByteRange", b"/Type /Sig", b"/Type/Sig", b"/DSS", b"/DocTimeStamp")
_PNG_MIME_TYPE = "image/png"


@dataclass(frozen=True)
class _RevisionPairContext:
    total_revs: int
    from_rev_num: int
    to_rev_num: int
    is_sig_delta: bool
    sig_widgets_by_page: dict[int, list[tuple[float, float, float, float]]]


def _to_luma(rgb: np.ndarray) -> np.ndarray:
    return np.asarray(Image.fromarray(rgb).convert("L"), dtype=np.uint8)


def _clamp_ratio(value: float, limit: float) -> float:
    if limit <= 0.0:
        return 0.0
    return round(min(1.0, max(0.0, value / limit)), 4)


def _render_diff_artifact(
    first_rgb: np.ndarray,
    latest_rgb: np.ndarray,
    change_mask: np.ndarray,
) -> bytes:
    """Render side-by-side revision comparison with changed regions highlighted in red."""
    target_h = max(first_rgb.shape[0], latest_rgb.shape[0])
    target_w = max(first_rgb.shape[1], latest_rgb.shape[1])

    left = Image.fromarray(first_rgb).resize((target_w, target_h))
    right = Image.fromarray(latest_rgb).resize((target_w, target_h)).convert("RGBA")

    overlay = np.zeros((target_h, target_w, 4), dtype=np.uint8)
    resized_mask = np.asarray(
        Image.fromarray(change_mask).resize((target_w, target_h), Image.Resampling.NEAREST)
    )
    changed = resized_mask > 0
    overlay[changed] = [239, 68, 68, 120]
    right_highlighted = Image.alpha_composite(right, Image.fromarray(overlay, mode="RGBA")).convert(
        "RGB"
    )

    canvas = Image.new("RGB", (target_w * 2 + 12, target_h), color=(24, 24, 27))
    canvas.paste(left, (0, 0))
    canvas.paste(right_highlighted, (target_w + 12, 0))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([(target_w + 2, 0), (target_w + 9, target_h)], fill=(239, 68, 68))
    return encode_png(canvas)


def _extract_page_word_spans(page: Any) -> list[dict[str, Any]]:
    pw = float(page.width or 0.0)
    ph = float(page.height or 0.0)
    words_raw = page.extract_words(keep_blank_chars=False, use_text_flow=False) or []
    spans: list[dict[str, Any]] = []
    for w in words_raw:
        txt = str(w.get("text") or "").strip()
        if not txt:
            continue
        x0 = float(w.get("x0") or 0.0)
        top = float(w.get("top") or 0.0)
        x1 = float(w.get("x1") or x0)
        bot = float(w.get("bottom") or top)
        bbox = (
            _clamp_ratio(x0, pw),
            _clamp_ratio(top, ph),
            _clamp_ratio(x1, pw),
            _clamp_ratio(bot, ph),
        )
        spans.append({"text": txt, "bbox": bbox})
    return spans


def _extract_revision_page_words(
    rev_bytes: bytes,
    *,
    max_pages: int,
) -> list[list[dict[str, Any]]]:
    """Extract normalized word tokens and bboxes per page from a single PDF revision."""
    try:
        with pdfplumber.open(io.BytesIO(rev_bytes)) as pdf:
            return [_extract_page_word_spans(page) for page in list(pdf.pages)[:max_pages]]
    except Exception:
        return []


def _is_sig_annotation(annot: pikepdf.Dictionary) -> bool:
    if str(annot.get("/FT", "")) == "/Sig":
        return True
    parent = annot.get("/Parent")
    return isinstance(parent, pikepdf.Dictionary) and str(parent.get("/FT", "")) == "/Sig"


def _normalize_pdf_rect(
    rect: Any,
    px0: float,
    py1: float,
    pw: float,
    ph: float,
) -> tuple[float, float, float, float] | None:
    if not isinstance(rect, pikepdf.Array) or len(rect) != 4:
        return None
    rx0, ry0, rx1, ry1 = (float(rect[i]) for i in range(4))
    # Convert bottom-left PDF coordinates to top-left normalized bbox.
    nx1 = _clamp_ratio(min(rx0, rx1) - px0, pw)
    nx2 = _clamp_ratio(max(rx0, rx1) - px0, pw)
    ny1 = _clamp_ratio(py1 - max(ry0, ry1), ph)
    ny2 = _clamp_ratio(py1 - min(ry0, ry1), ph)
    return (nx1, ny1, nx2, ny2)


def _extract_page_sig_rects(page: Any) -> list[tuple[float, float, float, float]]:
    annots = page.obj.get("/Annots")
    mediabox = page.obj.get("/MediaBox")
    if not isinstance(annots, pikepdf.Array):
        return []
    if not isinstance(mediabox, pikepdf.Array) or len(mediabox) != 4:
        return []

    px0, py0, px1, py1 = (float(mediabox[i]) for i in range(4))
    pw = abs(px1 - px0)
    ph = abs(py1 - py0)
    if pw <= 0.0 or ph <= 0.0:
        return []

    rects: list[tuple[float, float, float, float]] = []
    for annot in annots:
        if not isinstance(annot, pikepdf.Dictionary) or not _is_sig_annotation(annot):
            continue
        norm_rect = _normalize_pdf_rect(annot.get("/Rect"), px0, py1, pw, ph)
        if norm_rect is not None:
            rects.append(norm_rect)
    return rects


def _extract_sig_widget_bboxes(
    rev_bytes: bytes,
    *,
    max_pages: int,
) -> dict[int, list[tuple[float, float, float, float]]]:
    """Collect normalized bounding boxes of ``/Sig`` widget annotations per page."""
    by_page: dict[int, list[tuple[float, float, float, float]]] = {}
    try:
        with pikepdf.open(io.BytesIO(rev_bytes)) as pdf:
            for idx, page in enumerate(list(pdf.pages)[:max_pages], start=1):
                rects = _extract_page_sig_rects(page)
                if rects:
                    by_page[idx] = rects
    except Exception:
        return {}
    return by_page


def _boxes_inside_any(
    boxes: list[tuple[float, float, float, float]],
    containers: list[tuple[float, float, float, float]],
    *,
    pad: float = 0.03,
) -> bool:
    if not boxes or not containers:
        return False
    for bx1, by1, bx2, by2 in boxes:
        matched = False
        for cx1, cy1, cx2, cy2 in containers:
            if bx1 >= cx1 - pad and by1 >= cy1 - pad and bx2 <= cx2 + pad and by2 <= cy2 + pad:
                matched = True
                break
        if not matched:
            return False
    return True


def _is_signature_bookkeeping_delta(prev_rev: bytes, curr_rev: bytes) -> bool:
    """Return True when the incremental bytes added in ``curr_rev`` represent signature/DSS data."""
    delta = curr_rev[len(prev_rev) :]
    if not delta:
        return False
    return any(marker in delta for marker in _SIGNATURE_DELTA_MARKERS)


def _diff_page_words(
    prev_words: list[dict[str, Any]],
    curr_words: list[dict[str, Any]],
    *,
    page_num: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Diff word sequences between consecutive revisions, separating numeric/amount diffs."""
    prev_tokens = [str(w["text"]) for w in prev_words]
    curr_tokens = [str(w["text"]) for w in curr_words]
    if prev_tokens == curr_tokens:
        return [], []

    matcher = difflib.SequenceMatcher(a=prev_tokens, b=curr_tokens, autojunk=False)
    numeric_diffs: list[dict[str, Any]] = []
    other_diffs: list[dict[str, Any]] = []

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        before_slice = prev_words[i1:i2]
        after_slice = curr_words[j1:j2]
        before_text = " ".join(str(w["text"]) for w in before_slice).strip()
        after_text = " ".join(str(w["text"]) for w in after_slice).strip()
        ref_slice = after_slice or before_slice
        bbox = ref_slice[0]["bbox"] if ref_slice else None
        entry: dict[str, Any] = {
            "page": page_num,
            "op": tag,
            "before": before_text,
            "after": after_text,
            "bbox": list(bbox) if bbox else None,
        }
        if _AMOUNT_OR_ID_TOKEN_RE.search(before_text) or _AMOUNT_OR_ID_TOKEN_RE.search(after_text):
            numeric_diffs.append(entry)
        else:
            other_diffs.append(entry)

    return numeric_diffs, other_diffs


def _resolve_diff_bbox(
    first_diff: dict[str, Any],
    boxes: list[tuple[float, float, float, float]],
) -> tuple[float, float, float, float] | None:
    raw_bbox = first_diff.get("bbox")
    if isinstance(raw_bbox, list) and len(raw_bbox) == 4:
        return cast(tuple[float, float, float, float], tuple(raw_bbox))
    if boxes:
        return boxes[0]
    return None


def _build_diff_evidence(
    diff_png: bytes | None,
    ctx: _RevisionPairContext,
    page_num: int,
) -> GeneratedEvidence | None:
    if diff_png is None:
        return None
    return GeneratedEvidence(
        kind="pdf_revision_diff",
        mime_type=_PNG_MIME_TYPE,
        data=diff_png,
        file_name=f"revision-diff-r{ctx.from_rev_num}to{ctx.to_rev_num}-p{page_num}.png",
    )


def _compute_page_visual_diff(
    prev_rgb: np.ndarray,
    curr_rgb: np.ndarray,
    *,
    has_text_diffs: bool,
) -> tuple[float, list[tuple[float, float, float, float]], bytes | None]:
    if prev_rgb.shape != curr_rgb.shape:
        curr_resized = np.asarray(
            Image.fromarray(curr_rgb).resize((prev_rgb.shape[1], prev_rgb.shape[0])),
            dtype=np.uint8,
        )
    else:
        curr_resized = curr_rgb

    prev_gray = _to_luma(prev_rgb)
    curr_gray = _to_luma(curr_resized)
    raw_score, raw_diff = cast(
        tuple[float, np.ndarray],
        structural_similarity(prev_gray, curr_gray, full=True),
    )
    score = float(raw_score)
    if score >= 0.995 and not has_text_diffs:
        return score, [], None

    diff_map = np.asarray(raw_diff, dtype=np.float32)
    change_mask = ((1.0 - diff_map) > 0.25).astype(np.uint8) * 255
    boxes = contours_to_normalized_bboxes(change_mask, min_area=24, limit=5)
    diff_png = _render_diff_artifact(prev_rgb, curr_resized, change_mask)
    return score, boxes, diff_png


def _build_amount_altered_finding(
    ctx: _RevisionPairContext,
    page_num: int,
    numeric_diffs: list[dict[str, Any]],
    other_diffs: list[dict[str, Any]],
    score: float,
    boxes: list[tuple[float, float, float, float]],
) -> FraudFinding:
    first_diff = numeric_diffs[0]
    return FraudFinding(
        detector="pdf_revision_diff",
        tier=1,
        code="PDF_REVISION_AMOUNT_ALTERED",
        severity="critical",
        signal_class="hard",
        signal_family="pdf_revision_diff",
        confidence=0.96,
        title="Numeric amount or identifier altered across PDF revisions",
        detail=(
            f"Revision {ctx.from_rev_num} -> {ctx.to_rev_num} page {page_num} altered "
            f"numeric token(s): {first_diff['before']!r} -> {first_diff['after']!r} "
            f"(SSIM={score:.4f})."
        ),
        page=page_num,
        bbox=_resolve_diff_bbox(first_diff, boxes),
        evidence_data={
            "kind": "revision_diff_summary",
            "revision_count": ctx.total_revs,
            "from_revision": ctx.from_rev_num,
            "to_revision": ctx.to_rev_num,
            "ssim_score": round(score, 4),
            "text_diffs": (numeric_diffs + other_diffs)[:20],
        },
    )


def _build_text_altered_finding(
    ctx: _RevisionPairContext,
    page_num: int,
    other_diffs: list[dict[str, Any]],
    score: float,
    boxes: list[tuple[float, float, float, float]],
) -> FraudFinding:
    first_diff = other_diffs[0]
    return FraudFinding(
        detector="pdf_revision_diff",
        tier=1,
        code="PDF_REVISION_TEXT_ALTERED",
        severity="high",
        signal_class="corroborating",
        signal_family="pdf_revision_diff",
        confidence=0.85,
        title="Text content modified across PDF revisions",
        detail=(
            f"Revision {ctx.from_rev_num} -> {ctx.to_rev_num} page {page_num} altered text: "
            f"{first_diff['before']!r} -> {first_diff['after']!r} (SSIM={score:.4f})."
        ),
        page=page_num,
        bbox=_resolve_diff_bbox(first_diff, boxes),
        evidence_data={
            "kind": "revision_diff_summary",
            "revision_count": ctx.total_revs,
            "from_revision": ctx.from_rev_num,
            "to_revision": ctx.to_rev_num,
            "ssim_score": round(score, 4),
            "text_diffs": other_diffs[:20],
        },
    )


def _build_visual_change_finding(
    ctx: _RevisionPairContext,
    page_num: int,
    score: float,
    boxes: list[tuple[float, float, float, float]],
) -> FraudFinding:
    return FraudFinding(
        detector="pdf_revision_diff",
        tier=1,
        code="PDF_REVISION_VISUAL_CHANGE",
        severity="critical",
        signal_class="hard",
        signal_family="pdf_revision_diff",
        confidence=0.95,
        title="Visible content altered across PDF revisions",
        detail=(
            f"Revision {ctx.from_rev_num} vs {ctx.to_rev_num} page {page_num} differs visually "
            f"(SSIM={score:.4f}, changed_regions={len(boxes)})."
        ),
        page=page_num,
        bbox=boxes[0] if boxes else None,
        evidence_data={
            "kind": "revision_diff_summary",
            "revision_count": ctx.total_revs,
            "from_revision": ctx.from_rev_num,
            "to_revision": ctx.to_rev_num,
            "ssim_score": round(score, 4),
            "changed_regions": len(boxes),
            "text_diffs": [],
        },
    )


def _build_benign_sig_finding(ctx: _RevisionPairContext) -> FraudFinding:
    return FraudFinding(
        detector="pdf_revision_diff",
        tier=1,
        code="PDF_REVISION_BENIGN_SIGNATURE",
        severity="low",
        signal_class="contextual",
        signal_family="pdf_revision_diff",
        confidence=0.25,
        title="Incremental revision contains only signature/DSS bookkeeping",
        detail=(
            f"Revision {ctx.from_rev_num} -> {ctx.to_rev_num} appends digital signature or "
            "DSS/timestamp metadata without altering document content."
        ),
        evidence_data={
            "kind": "revision_diff_summary",
            "revision_count": ctx.total_revs,
            "from_revision": ctx.from_rev_num,
            "to_revision": ctx.to_rev_num,
            "ssim_score": 1.0,
            "signature_bookkeeping": True,
            "text_diffs": [],
        },
    )


def _page_words_at(
    words_pages: list[list[dict[str, Any]]],
    page_idx: int,
) -> list[dict[str, Any]]:
    if page_idx < len(words_pages):
        return words_pages[page_idx]
    return []


def _evaluate_page_revision_diff(
    ctx: _RevisionPairContext,
    page_idx: int,
    prev_pages: list[np.ndarray],
    curr_pages: list[np.ndarray],
    prev_words_pages: list[list[dict[str, Any]]],
    curr_words_pages: list[list[dict[str, Any]]],
) -> tuple[FraudFinding | None, GeneratedEvidence | None]:
    page_num = page_idx + 1
    numeric_diffs, other_diffs = _diff_page_words(
        _page_words_at(prev_words_pages, page_idx),
        _page_words_at(curr_words_pages, page_idx),
        page_num=page_num,
    )

    score = 1.0
    boxes: list[tuple[float, float, float, float]] = []
    diff_png: bytes | None = None
    if page_idx < len(prev_pages) and page_idx < len(curr_pages):
        score, boxes, diff_png = _compute_page_visual_diff(
            prev_pages[page_idx],
            curr_pages[page_idx],
            has_text_diffs=bool(numeric_diffs or other_diffs),
        )

    if numeric_diffs:
        finding = _build_amount_altered_finding(
            ctx, page_num, numeric_diffs, other_diffs, score, boxes
        )
        return finding, _build_diff_evidence(diff_png, ctx, page_num)

    if other_diffs:
        finding = _build_text_altered_finding(ctx, page_num, other_diffs, score, boxes)
        ev_png = diff_png if score < 0.995 else None
        return finding, _build_diff_evidence(ev_png, ctx, page_num)

    if score >= 0.995:
        return None, None

    # If this revision is a signature/DSS revision and visual delta is strictly inside a /Sig widget, treat as benign.
    sig_rects = ctx.sig_widgets_by_page.get(page_num, [])
    if ctx.is_sig_delta and boxes and _boxes_inside_any(boxes, sig_rects):
        return None, None

    finding = _build_visual_change_finding(ctx, page_num, score, boxes)
    return finding, _build_diff_evidence(diff_png, ctx, page_num)


def _render_and_extract_revisions(
    revisions: list[bytes],
    *,
    max_pages: int,
) -> tuple[list[list[np.ndarray]], list[list[list[dict[str, Any]]]]]:
    rendered_revs: list[list[np.ndarray]] = []
    words_revs: list[list[list[dict[str, Any]]]] = []
    for rev in revisions:
        try:
            rendered_revs.append(
                render_pages_rgb(rev, "application/pdf", max_pages=max_pages, dpi=120)
            )
        except Exception:
            rendered_revs.append([])
        words_revs.append(_extract_revision_page_words(rev, max_pages=max_pages))
    return rendered_revs, words_revs


def _analyze_revision_pair(
    ctx: _RevisionPairContext,
    prev_pages: list[np.ndarray],
    curr_pages: list[np.ndarray],
    prev_words_pages: list[list[dict[str, Any]]],
    curr_words_pages: list[list[dict[str, Any]]],
    findings: list[FraudFinding],
    evidence: list[tuple[int, GeneratedEvidence]],
) -> None:
    page_count = max(
        min(len(prev_pages), len(curr_pages)),
        min(len(prev_words_pages), len(curr_words_pages)),
    )
    pair_had_content_finding = False

    for page_idx in range(page_count):
        finding, ev = _evaluate_page_revision_diff(
            ctx,
            page_idx,
            prev_pages,
            curr_pages,
            prev_words_pages,
            curr_words_pages,
        )
        if finding is None:
            continue
        pair_had_content_finding = True
        idx = len(findings)
        findings.append(finding)
        if ev is not None:
            evidence.append((idx, ev))

    if ctx.is_sig_delta and not pair_had_content_finding:
        findings.append(_build_benign_sig_finding(ctx))


def analyze_pdf_revision_diff(data: bytes, *, max_pages: int = 10) -> DetectorResult:
    """Compare consecutive PDF incremental revisions via SSIM + text-layer diff."""
    revisions = extract_pdf_revisions_safe(data)
    if len(revisions) < 2:
        return DetectorResult()

    findings: list[FraudFinding] = []
    evidence: list[tuple[int, GeneratedEvidence]] = []
    rendered_revs, words_revs = _render_and_extract_revisions(revisions, max_pages=max_pages)
    total_revs = len(revisions)

    for rev_idx in range(total_revs - 1):
        prev_rev_bytes = revisions[rev_idx]
        curr_rev_bytes = revisions[rev_idx + 1]
        is_sig_delta = _is_signature_bookkeeping_delta(prev_rev_bytes, curr_rev_bytes)
        sig_widgets_by_page = (
            _extract_sig_widget_bboxes(curr_rev_bytes, max_pages=max_pages) if is_sig_delta else {}
        )
        ctx = _RevisionPairContext(
            total_revs=total_revs,
            from_rev_num=rev_idx + 1,
            to_rev_num=rev_idx + 2,
            is_sig_delta=is_sig_delta,
            sig_widgets_by_page=sig_widgets_by_page,
        )
        _analyze_revision_pair(
            ctx,
            rendered_revs[rev_idx],
            rendered_revs[rev_idx + 1],
            words_revs[rev_idx],
            words_revs[rev_idx + 1],
            findings,
            evidence,
        )

    return DetectorResult(findings=findings, evidence=evidence)
