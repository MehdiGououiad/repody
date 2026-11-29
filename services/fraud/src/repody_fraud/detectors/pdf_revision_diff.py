"""Tier-1 consecutive PDF revision visual (SSIM) + text-layer forensic diff detector."""

from __future__ import annotations

import difflib
import io
import re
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


def _to_luma(rgb: np.ndarray) -> np.ndarray:
    return np.asarray(Image.fromarray(rgb).convert("L"), dtype=np.uint8)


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


def _extract_revision_page_words(
    rev_bytes: bytes,
    *,
    max_pages: int,
) -> list[list[dict[str, Any]]]:
    """Extract normalized word tokens and bboxes per page from a single PDF revision."""
    pages_words: list[list[dict[str, Any]]] = []
    try:
        with pdfplumber.open(io.BytesIO(rev_bytes)) as pdf:
            for page in list(pdf.pages)[:max_pages]:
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
                        round(min(1.0, max(0.0, x0 / pw)), 4) if pw > 0 else 0.0,
                        round(min(1.0, max(0.0, top / ph)), 4) if ph > 0 else 0.0,
                        round(min(1.0, max(0.0, x1 / pw)), 4) if pw > 0 else 0.0,
                        round(min(1.0, max(0.0, bot / ph)), 4) if ph > 0 else 0.0,
                    )
                    spans.append({"text": txt, "bbox": bbox})
                pages_words.append(spans)
    except Exception:
        return []
    return pages_words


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
                annots = page.obj.get("/Annots")
                if not isinstance(annots, pikepdf.Array):
                    continue
                mediabox = page.obj.get("/MediaBox")
                if not isinstance(mediabox, pikepdf.Array) or len(mediabox) != 4:
                    continue
                px0, py0, px1, py1 = (float(mediabox[i]) for i in range(4))
                pw = abs(px1 - px0)
                ph = abs(py1 - py0)
                if pw <= 0.0 or ph <= 0.0:
                    continue
                rects: list[tuple[float, float, float, float]] = []
                for annot in annots:
                    if not isinstance(annot, pikepdf.Dictionary):
                        continue
                    if str(annot.get("/FT", "")) != "/Sig":
                        parent = annot.get("/Parent")
                        if not (
                            isinstance(parent, pikepdf.Dictionary)
                            and str(parent.get("/FT", "")) == "/Sig"
                        ):
                            continue
                    rect = annot.get("/Rect")
                    if isinstance(rect, pikepdf.Array) and len(rect) == 4:
                        rx0, ry0, rx1, ry1 = (float(rect[i]) for i in range(4))
                        # Convert bottom-left PDF coordinates to top-left normalized bbox.
                        nx1 = round(min(1.0, max(0.0, (min(rx0, rx1) - px0) / pw)), 4)
                        nx2 = round(min(1.0, max(0.0, (max(rx0, rx1) - px0) / pw)), 4)
                        ny1 = round(min(1.0, max(0.0, (py1 - max(ry0, ry1)) / ph)), 4)
                        ny2 = round(min(1.0, max(0.0, (py1 - min(ry0, ry1)) / ph)), 4)
                        rects.append((nx1, ny1, nx2, ny2))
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


def analyze_pdf_revision_diff(data: bytes, *, max_pages: int = 10) -> DetectorResult:
    """Compare consecutive PDF incremental revisions via SSIM + text-layer diff."""
    revisions = extract_pdf_revisions_safe(data)
    if len(revisions) < 2:
        return DetectorResult()

    findings: list[FraudFinding] = []
    evidence: list[tuple[int, GeneratedEvidence]] = []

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

    total_revs = len(revisions)

    for rev_idx in range(total_revs - 1):
        from_rev_num = rev_idx + 1
        to_rev_num = rev_idx + 2
        prev_rev_bytes = revisions[rev_idx]
        curr_rev_bytes = revisions[rev_idx + 1]
        prev_pages = rendered_revs[rev_idx]
        curr_pages = rendered_revs[rev_idx + 1]
        prev_words_pages = words_revs[rev_idx]
        curr_words_pages = words_revs[rev_idx + 1]

        is_sig_delta = _is_signature_bookkeeping_delta(prev_rev_bytes, curr_rev_bytes)
        sig_widgets_by_page = (
            _extract_sig_widget_bboxes(curr_rev_bytes, max_pages=max_pages) if is_sig_delta else {}
        )
        pair_had_content_finding = False

        page_count = max(
            min(len(prev_pages), len(curr_pages)),
            min(len(prev_words_pages), len(curr_words_pages)),
        )

        for page_idx in range(page_count):
            page_num = page_idx + 1
            prev_words = prev_words_pages[page_idx] if page_idx < len(prev_words_pages) else []
            curr_words = curr_words_pages[page_idx] if page_idx < len(curr_words_pages) else []
            numeric_diffs, other_diffs = _diff_page_words(
                prev_words,
                curr_words,
                page_num=page_num,
            )

            score = 1.0
            boxes: list[tuple[float, float, float, float]] = []
            diff_png: bytes | None = None
            if page_idx < len(prev_pages) and page_idx < len(curr_pages):
                prev_rgb = prev_pages[page_idx]
                curr_rgb = curr_pages[page_idx]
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
                diff_map = np.asarray(raw_diff, dtype=np.float32)
                if score < 0.995 or numeric_diffs or other_diffs:
                    change_mask = ((1.0 - diff_map) > 0.25).astype(np.uint8) * 255
                    boxes = contours_to_normalized_bboxes(change_mask, min_area=24, limit=5)
                    diff_png = _render_diff_artifact(prev_rgb, curr_resized, change_mask)

            if numeric_diffs:
                pair_had_content_finding = True
                first_diff = numeric_diffs[0]
                text_bbox = (
                    tuple(first_diff["bbox"])
                    if isinstance(first_diff.get("bbox"), list) and len(first_diff["bbox"]) == 4
                    else (boxes[0] if boxes else None)
                )
                idx = len(findings)
                findings.append(
                    FraudFinding(
                        detector="pdf_revision_diff",
                        tier=1,
                        code="PDF_REVISION_AMOUNT_ALTERED",
                        severity="critical",
                        signal_class="hard",
                        signal_family="pdf_revision_diff",
                        confidence=0.96,
                        title="Numeric amount or identifier altered across PDF revisions",
                        detail=(
                            f"Revision {from_rev_num} -> {to_rev_num} page {page_num} altered "
                            f"numeric token(s): {first_diff['before']!r} -> {first_diff['after']!r} "
                            f"(SSIM={score:.4f})."
                        ),
                        page=page_num,
                        bbox=cast(tuple[float, float, float, float] | None, text_bbox),
                        evidence_data={
                            "kind": "revision_diff_summary",
                            "revision_count": total_revs,
                            "from_revision": from_rev_num,
                            "to_revision": to_rev_num,
                            "ssim_score": round(score, 4),
                            "text_diffs": (numeric_diffs + other_diffs)[:20],
                        },
                    )
                )
                if diff_png is not None:
                    evidence.append(
                        (
                            idx,
                            GeneratedEvidence(
                                kind="pdf_revision_diff",
                                mime_type="image/png",
                                data=diff_png,
                                file_name=f"revision-diff-r{from_rev_num}to{to_rev_num}-p{page_num}.png",
                            ),
                        )
                    )
                continue

            if other_diffs:
                pair_had_content_finding = True
                first_diff = other_diffs[0]
                text_bbox = (
                    tuple(first_diff["bbox"])
                    if isinstance(first_diff.get("bbox"), list) and len(first_diff["bbox"]) == 4
                    else (boxes[0] if boxes else None)
                )
                idx = len(findings)
                findings.append(
                    FraudFinding(
                        detector="pdf_revision_diff",
                        tier=1,
                        code="PDF_REVISION_TEXT_ALTERED",
                        severity="high",
                        signal_class="corroborating",
                        signal_family="pdf_revision_diff",
                        confidence=0.85,
                        title="Text content modified across PDF revisions",
                        detail=(
                            f"Revision {from_rev_num} -> {to_rev_num} page {page_num} altered text: "
                            f"{first_diff['before']!r} -> {first_diff['after']!r} (SSIM={score:.4f})."
                        ),
                        page=page_num,
                        bbox=cast(tuple[float, float, float, float] | None, text_bbox),
                        evidence_data={
                            "kind": "revision_diff_summary",
                            "revision_count": total_revs,
                            "from_revision": from_rev_num,
                            "to_revision": to_rev_num,
                            "ssim_score": round(score, 4),
                            "text_diffs": other_diffs[:20],
                        },
                    )
                )
                if diff_png is not None and score < 0.995:
                    evidence.append(
                        (
                            idx,
                            GeneratedEvidence(
                                kind="pdf_revision_diff",
                                mime_type="image/png",
                                data=diff_png,
                                file_name=f"revision-diff-r{from_rev_num}to{to_rev_num}-p{page_num}.png",
                            ),
                        )
                    )
                continue

            if score < 0.995:
                # If this revision is a signature/DSS revision and visual delta is strictly inside a /Sig widget, treat as benign.
                sig_rects = sig_widgets_by_page.get(page_num, [])
                if is_sig_delta and boxes and _boxes_inside_any(boxes, sig_rects):
                    continue

                pair_had_content_finding = True
                idx = len(findings)
                findings.append(
                    FraudFinding(
                        detector="pdf_revision_diff",
                        tier=1,
                        code="PDF_REVISION_VISUAL_CHANGE",
                        severity="critical",
                        signal_class="hard",
                        signal_family="pdf_revision_diff",
                        confidence=0.95,
                        title="Visible content altered across PDF revisions",
                        detail=(
                            f"Revision {from_rev_num} vs {to_rev_num} page {page_num} differs visually "
                            f"(SSIM={score:.4f}, changed_regions={len(boxes)})."
                        ),
                        page=page_num,
                        bbox=boxes[0] if boxes else None,
                        evidence_data={
                            "kind": "revision_diff_summary",
                            "revision_count": total_revs,
                            "from_revision": from_rev_num,
                            "to_revision": to_rev_num,
                            "ssim_score": round(score, 4),
                            "changed_regions": len(boxes),
                            "text_diffs": [],
                        },
                    )
                )
                if diff_png is not None:
                    evidence.append(
                        (
                            idx,
                            GeneratedEvidence(
                                kind="pdf_revision_diff",
                                mime_type="image/png",
                                data=diff_png,
                                file_name=f"revision-diff-r{from_rev_num}to{to_rev_num}-p{page_num}.png",
                            ),
                        )
                    )

        if is_sig_delta and not pair_had_content_finding:
            findings.append(
                FraudFinding(
                    detector="pdf_revision_diff",
                    tier=1,
                    code="PDF_REVISION_BENIGN_SIGNATURE",
                    severity="low",
                    signal_class="contextual",
                    signal_family="pdf_revision_diff",
                    confidence=0.25,
                    title="Incremental revision contains only signature/DSS bookkeeping",
                    detail=(
                        f"Revision {from_rev_num} -> {to_rev_num} appends digital signature or "
                        "DSS/timestamp metadata without altering document content."
                    ),
                    evidence_data={
                        "kind": "revision_diff_summary",
                        "revision_count": total_revs,
                        "from_revision": from_rev_num,
                        "to_revision": to_rev_num,
                        "ssim_score": 1.0,
                        "signature_bookkeeping": True,
                        "text_diffs": [],
                    },
                )
            )

    return DetectorResult(findings=findings, evidence=evidence)
