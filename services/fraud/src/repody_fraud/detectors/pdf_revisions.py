"""PDF edit history: saves appended after creation, and text or visual changes across revisions.

An incremental update alone is context: signing or filling a form appends one.
- Text differences between saved versions emit ``PDF_REVISION_AMOUNT_ALTERED`` or
  ``PDF_REVISION_TEXT_ALTERED`` (with Unicode NFKC + bidi normalization for Arabic/French PDFs).
- When text spans are unchanged, a bounded grayscale pixel diff compares rendered pages (masking
  legitimate ``/FT /Sig`` signature widget rectangles so visible Barid eSign / PAdES stamps never
  false-positive) to catch outlined-font, image-patch, annotation, and shadow-attack edits as
  ``PDF_REVISION_VISUAL_ALTERED``.
"""

from __future__ import annotations

import difflib
import io
import math
import re
import unicodedata
from contextlib import closing
from typing import Any

import pikepdf
import pypdfium2 as pdfium
from PIL import Image, ImageChops, ImageDraw

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.document import PDFIUM_LOCK, BBox, norm_bbox

# Amounts, IBAN/RIB-like identifiers, and numbers of three or more digits.
_AMOUNT_OR_ID_RE = re.compile(
    r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}"
    r"|(?:[€$£¥]|EUR|USD|GBP|CHF|MAD|DH|DHS)?\s*[+-]?\d{1,3}(?:[.,\s]\d{3})*(?:[.,]\d{2})\b"
    r"|\b\d{3,}\b"
)
_BIDI_CONTROLS = str.maketrans(
    "", "", "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)
_MAX_COMPARED_REVISIONS = 8
_MAX_PIXEL_DIFF_PAIRS = 4
_MAX_CHARS_PER_PAGE = 50_000
_DIFF_DPI = 72
_DIFF_MAX_PAGE_PIXELS = 400_000
_DIFF_INTENSITY_THRESHOLD = 36
_DIFF_MIN_CHANGED_PIXELS = 24
_SIG_MASK_PAD_PX = 4

# Token text (normalized) and its (start_char, end_char) index range inside the page's textpage.
WordSpan = tuple[str, int, int]


def _normalize_token(raw_token: str) -> str:
    """Normalize Arabic/French presentation forms and strip invisible bidi controls."""
    return unicodedata.normalize("NFKC", raw_token).translate(_BIDI_CONTROLS).strip()


def _extract_page_word_spans(page: pdfium.PdfPage) -> list[WordSpan]:
    """Extract whitespace-delimited normalized words and char-index spans."""
    with closing(page.get_textpage()) as textpage:
        n_chars = min(textpage.count_chars(), _MAX_CHARS_PER_PAGE)
        if n_chars <= 0:
            return []
        text = textpage.get_text_range(0, n_chars)
        words: list[WordSpan] = []
        length = min(len(text), n_chars)
        idx = 0
        while idx < length:
            while idx < length and text[idx].isspace():
                idx += 1
            if idx >= length:
                break
            start = idx
            while idx < length and not text[idx].isspace():
                idx += 1
            token = _normalize_token(text[start:idx])
            if token:
                words.append((token, start, idx))
        return words


def _page_word_spans(revision: bytes, *, max_pages: int) -> list[list[WordSpan]] | None:
    """Words and their char spans, per page, of one saved version (``None`` if unreadable)."""
    try:
        with PDFIUM_LOCK, closing(pdfium.PdfDocument(revision)) as pdf:
            pages: list[list[WordSpan]] = []
            for index in range(min(len(pdf), max_pages)):
                with closing(pdf[index]) as page:
                    pages.append(_extract_page_word_spans(page))
            return pages
    except (pdfium.PdfiumError, ValueError, RuntimeError):
        return None


def _lookup_bboxes(
    revision: bytes,
    requests: list[tuple[int, int, int]],
) -> dict[tuple[int, int, int], BBox]:
    """Compute normalized bounding boxes lazily only for changed diff hunks."""
    if not requests:
        return {}
    by_page: dict[int, list[tuple[int, int]]] = {}
    for page_idx, start, end in requests:
        by_page.setdefault(page_idx, []).append((start, end))
    resolved: dict[tuple[int, int, int], BBox] = {}
    try:
        with PDFIUM_LOCK, closing(pdfium.PdfDocument(revision)) as pdf:
            for page_idx, spans in by_page.items():
                if page_idx >= len(pdf):
                    continue
                with closing(pdf[page_idx]) as page:
                    width, height = page.get_size()
                    with closing(page.get_textpage()) as textpage:
                        for start, end in spans:
                            left = float("inf")
                            bottom = float("inf")
                            right = float("-inf")
                            top = float("-inf")
                            for pos in range(start, end):
                                try:
                                    c_left, c_bottom, c_right, c_top = textpage.get_charbox(pos)
                                except pdfium.PdfiumError:
                                    continue
                                left = min(left, c_left)
                                bottom = min(bottom, c_bottom)
                                right = max(right, c_right)
                                top = max(top, c_top)
                            if left <= right and bottom <= top:
                                resolved[(page_idx, start, end)] = norm_bbox(
                                    (left, bottom, right, top), width, height
                                )
                            else:
                                resolved[(page_idx, start, end)] = (0.0, 0.0, 0.0, 0.0)
    except (pdfium.PdfiumError, ValueError, RuntimeError):
        return resolved
    return resolved


def _diff(
    before: list[WordSpan],
    after: list[WordSpan],
    page: int,
) -> list[tuple[dict[str, Any], tuple[str, int, int, int] | None]]:
    matcher = difflib.SequenceMatcher(
        a=[w[0] for w in before], b=[w[0] for w in after], autojunk=False
    )
    changes: list[tuple[dict[str, Any], tuple[str, int, int, int] | None]] = []
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "equal":
            continue
        old = " ".join(w[0] for w in before[i1:i2])
        new = " ".join(w[0] for w in after[j1:j2])
        anchor_ref: tuple[str, int, int, int] | None = None
        if j1 < j2:
            anchor_ref = ("after", page - 1, after[j1][1], after[j1][2])
        elif i1 < i2:
            anchor_ref = ("before", page - 1, before[i1][1], before[i1][2])
        changes.append(
            (
                {
                    "page": page,
                    "op": op,
                    "before": old,
                    "after": new,
                    "bbox": None,
                    "amount_or_id": bool(
                        _AMOUNT_OR_ID_RE.search(old) or _AMOUNT_OR_ID_RE.search(new)
                    ),
                },
                anchor_ref,
            )
        )
    return changes


def _compare_revisions(
    prev_words: list[list[WordSpan]],
    curr_words: list[list[WordSpan]],
    prev_bytes: bytes,
    curr_bytes: bytes,
) -> list[dict[str, Any]]:
    raw_changes: list[tuple[dict[str, Any], tuple[str, int, int, int] | None]] = [
        change
        for page in range(min(len(prev_words), len(curr_words)))
        for change in _diff(prev_words[page], curr_words[page], page + 1)
    ]
    after_reqs = [
        (ref[1], ref[2], ref[3]) for _, ref in raw_changes if ref is not None and ref[0] == "after"
    ]
    before_reqs = [
        (ref[1], ref[2], ref[3]) for _, ref in raw_changes if ref is not None and ref[0] == "before"
    ]
    after_boxes = _lookup_bboxes(curr_bytes, after_reqs)
    before_boxes = _lookup_bboxes(prev_bytes, before_reqs)

    changes: list[dict[str, Any]] = []
    for item, ref in raw_changes:
        if ref is not None:
            source, page_idx, start, end = ref
            box = (after_boxes if source == "after" else before_boxes).get((page_idx, start, end))
            if box is not None:
                item["bbox"] = list(box)
        changes.append(item)

    if len(prev_words) != len(curr_words):
        changes.append(
            {
                "page": min(len(prev_words), len(curr_words)) + 1,
                "op": "insert" if len(curr_words) > len(prev_words) else "delete",
                "before": f"{len(prev_words)} page(s)",
                "after": f"{len(curr_words)} page(s)",
                "bbox": None,
                "amount_or_id": False,
            }
        )
    return changes


def _is_signature_widget(annot: Any) -> bool:
    if not isinstance(annot, pikepdf.Dictionary):
        return False
    if annot.get("/Subtype") != pikepdf.Name.Widget:
        return False
    cursor: Any = annot
    for _ in range(8):
        if not isinstance(cursor, pikepdf.Dictionary):
            return False
        if cursor.get("/FT") == pikepdf.Name.Sig:
            return True
        cursor = cursor.get("/Parent")
    return False


def _signature_widget_boxes(revision: bytes, *, max_pages: int) -> dict[int, list[BBox]]:
    """Normalized ``/FT /Sig`` widget rectangles per 0-based page so visible stamps aren't flagged."""
    boxes_by_page: dict[int, list[BBox]] = {}
    try:
        with pikepdf.open(io.BytesIO(revision)) as pdf:
            for page_idx, page in enumerate(pdf.pages):
                if page_idx >= max_pages:
                    break
                annots = page.get("/Annots")
                if not isinstance(annots, pikepdf.Array):
                    continue
                mbox = page.mediabox
                mb_left, mb_bottom, mb_right, mb_top = (
                    float(mbox[0]),
                    float(mbox[1]),
                    float(mbox[2]),
                    float(mbox[3]),
                )
                width = mb_right - mb_left
                height = mb_top - mb_bottom
                if width <= 0 or height <= 0:
                    continue
                page_boxes: list[BBox] = []
                for annot in annots:
                    if not _is_signature_widget(annot):
                        continue
                    rect = annot.get("/Rect")
                    if not isinstance(rect, pikepdf.Array) or len(rect) != 4:
                        continue
                    r0, r1, r2, r3 = (
                        float(rect[0]),
                        float(rect[1]),
                        float(rect[2]),
                        float(rect[3]),
                    )
                    bounds = (
                        min(r0, r2) - mb_left,
                        min(r1, r3) - mb_bottom,
                        max(r0, r2) - mb_left,
                        max(r1, r3) - mb_bottom,
                    )
                    page_boxes.append(norm_bbox(bounds, width, height))
                if page_boxes:
                    boxes_by_page[page_idx] = page_boxes
    except (pikepdf.PasswordError, pikepdf.PdfError, ValueError, TypeError):
        return boxes_by_page
    return boxes_by_page


def _render_grayscale_pages(revision: bytes, *, max_pages: int) -> list[Image.Image] | None:
    """Render bounded grayscale pages for visual revision diffing."""
    rendered: list[Image.Image] = []
    try:
        with PDFIUM_LOCK, closing(pdfium.PdfDocument(revision)) as pdf:
            for index in range(min(len(pdf), max_pages)):
                with closing(pdf[index]) as page:
                    width, height = page.get_size()
                    if not (
                        math.isfinite(width) and math.isfinite(height) and width > 0 and height > 0
                    ):
                        return None
                    scale = min(_DIFF_DPI / 72.0, math.sqrt(_DIFF_MAX_PAGE_PIXELS / width / height))
                    with closing(page.render(scale=scale)) as bitmap:  # pyright: ignore[reportArgumentType]
                        rendered.append(bitmap.to_pil().convert("L"))
    except (pdfium.PdfiumError, ValueError, RuntimeError):
        for img in rendered:
            img.close()
        return None
    return rendered


def _mask_signature_boxes(mask: Image.Image, boxes: list[BBox]) -> None:
    if not boxes:
        return
    draw = ImageDraw.Draw(mask)
    w, h = mask.size
    for x0, y0, x1, y1 in boxes:
        px0 = max(0, int(x0 * w) - _SIG_MASK_PAD_PX)
        py0 = max(0, int(y0 * h) - _SIG_MASK_PAD_PX)
        px1 = min(w, int(x1 * w) + _SIG_MASK_PAD_PX)
        py1 = min(h, int(y1 * h) + _SIG_MASK_PAD_PX)
        if px1 > px0 and py1 > py0:
            draw.rectangle((px0, py0, px1, py1), fill=0)


def _compare_visual_revisions(
    prev_bytes: bytes, curr_bytes: bytes, *, max_pages: int
) -> list[dict[str, Any]]:
    """Detect rendered pixel differences across revisions outside ``/FT /Sig`` signature widgets."""
    prev_pages = _render_grayscale_pages(prev_bytes, max_pages=max_pages)
    if prev_pages is None:
        return []
    curr_pages = _render_grayscale_pages(curr_bytes, max_pages=max_pages)
    if curr_pages is None:
        for img in prev_pages:
            img.close()
        return []

    sig_boxes = _signature_widget_boxes(curr_bytes, max_pages=max_pages)
    diffs: list[dict[str, Any]] = []
    try:
        for idx in range(min(len(prev_pages), len(curr_pages))):
            prev_img = prev_pages[idx]
            curr_img = curr_pages[idx]
            if prev_img.size != curr_img.size:
                curr_resized = curr_img.resize(prev_img.size, Image.Resampling.BILINEAR)
            else:
                curr_resized = curr_img
            diff = ImageChops.difference(prev_img, curr_resized)
            mask = diff.point(
                [0] * _DIFF_INTENSITY_THRESHOLD + [255] * (256 - _DIFF_INTENSITY_THRESHOLD)
            )
            _mask_signature_boxes(mask, sig_boxes.get(idx, []))
            changed_pixels = mask.histogram()[255]
            raw_box = mask.getbbox()
            if changed_pixels >= _DIFF_MIN_CHANGED_PIXELS and raw_box is not None:
                w, h = mask.size
                diffs.append(
                    {
                        "page": idx + 1,
                        "changed_pixels": changed_pixels,
                        "total_pixels": w * h,
                        "bbox": [
                            round(raw_box[0] / w, 4),
                            round(raw_box[1] / h, 4),
                            round(raw_box[2] / w, 4),
                            round(raw_box[3] / h, 4),
                        ],
                    }
                )
    finally:
        for img in prev_pages:
            img.close()
        for img in curr_pages:
            img.close()
    return diffs


def _text_change_finding(
    changes: list[dict[str, Any]], *, from_rev: int, to_rev: int, total: int
) -> FraudFinding:
    first = next((c for c in changes if c["amount_or_id"]), changes[0])
    amounts = any(c["amount_or_id"] for c in changes)
    return FraudFinding(
        detector="pdf_revisions",
        code="PDF_REVISION_AMOUNT_ALTERED" if amounts else "PDF_REVISION_TEXT_ALTERED",
        severity="high",
        signal_class="hard",
        signal_family="pdf_revisions",
        confidence=0.92,
        title=(
            "An amount or identifier changed in a later save"
            if amounts
            else "Text changed in a later save"
        ),
        detail=(
            f"Version {from_rev} -> {to_rev}, page {first['page']}: "
            f"{first['before']!r} -> {first['after']!r}."
        ),
        page=first["page"],
        bbox=tuple(first["bbox"]) if first["bbox"] else None,
        evidence_data={
            "kind": "revision_text_diff",
            "revision_count": total,
            "from_revision": from_rev,
            "to_revision": to_rev,
            "text_diffs": changes[:20],
        },
    )


def _visual_change_finding(
    diffs: list[dict[str, Any]], *, from_rev: int, to_rev: int, total: int
) -> FraudFinding:
    first = diffs[0]
    return FraudFinding(
        detector="pdf_revisions",
        code="PDF_REVISION_VISUAL_ALTERED",
        severity="high",
        signal_class="hard",
        signal_family="pdf_revisions",
        confidence=0.90,
        title="Rendered page appearance changed in a later save",
        detail=(
            f"Version {from_rev} -> {to_rev}, page {first['page']}: visual content changed "
            f"outside signature fields ({first['changed_pixels']} pixels) without a text diff."
        ),
        page=first["page"],
        bbox=tuple(first["bbox"]),
        evidence_data={
            "kind": "revision_visual_diff",
            "revision_count": total,
            "from_revision": from_rev,
            "to_revision": to_rev,
            "visual_diffs": diffs[:20],
        },
    )


def _unreadable_revision_finding(unreadable_revs: list[int], total: int) -> FraudFinding:
    return FraudFinding(
        detector="pdf_revisions",
        code="PDF_REVISION_UNREADABLE",
        severity="medium",
        signal_class="contextual",
        signal_family="pdf_revisions",
        confidence=0.85,
        title="An earlier PDF revision could not be read",
        detail=(
            f"Revision(s) {', '.join(str(r) for r in unreadable_revs)} of {total} could not be "
            "parsed for comparison. A person should review the document."
        ),
        evidence_data={
            "kind": "revision_unreadable",
            "revision_count": total,
            "unreadable_revisions": unreadable_revs,
        },
    )


def _updates_finding(total: int) -> FraudFinding:
    return FraudFinding(
        detector="pdf_revisions",
        code="PDF_INCREMENTAL_UPDATES",
        severity="low",
        signal_class="contextual",
        signal_family="pdf_revisions",
        confidence=0.5,
        title="Saved again after creation",
        detail=(
            f"The PDF has {total} saved versions; no text or visual changes were detected "
            "outside signature fields."
        ),
        evidence_data={
            "kind": "incremental_revisions",
            "revision_count": total,
        },
    )


def analyze_pdf_revisions(
    data: bytes, revision_ends: list[int], *, max_pages: int
) -> list[FraudFinding]:
    """Compare original vs final revision and the last eight adjacent saved versions."""
    total = len(revision_ends)
    if total < 2:
        return []

    first = max(0, total - _MAX_COMPARED_REVISIONS)
    indices_needed = sorted({0, *range(first, total)})
    slices: dict[int, bytes] = {idx: data[: revision_ends[idx]] for idx in indices_needed}
    cache: dict[int, list[list[WordSpan]] | None] = {
        idx: _page_word_spans(slices[idx], max_pages=max_pages) for idx in indices_needed
    }
    unreadable = [idx + 1 for idx in indices_needed if cache[idx] is None]

    pairs: list[tuple[int, int]] = [(idx, idx + 1) for idx in range(first, total - 1)]
    if first > 0:
        # Always compare rev 0 -> rev -1 so appending > 8 dummy saves cannot hide an early edit.
        pairs.insert(0, (0, total - 1))

    findings: list[FraudFinding] = []
    pixel_diff_count = 0
    for left, right in pairs:
        prev_words = cache[left]
        curr_words = cache[right]
        if prev_words is None or curr_words is None:
            continue
        changes = _compare_revisions(prev_words, curr_words, slices[left], slices[right])
        if changes:
            findings.append(
                _text_change_finding(changes, from_rev=left + 1, to_rev=right + 1, total=total)
            )
            continue
        if pixel_diff_count < _MAX_PIXEL_DIFF_PAIRS:
            pixel_diff_count += 1
            visual_diffs = _compare_visual_revisions(
                slices[left], slices[right], max_pages=max_pages
            )
            if visual_diffs:
                findings.append(
                    _visual_change_finding(
                        visual_diffs, from_rev=left + 1, to_rev=right + 1, total=total
                    )
                )

    if unreadable:
        findings.append(_unreadable_revision_finding(unreadable, total))
    if not findings:
        findings.append(_updates_finding(total))
    return findings
