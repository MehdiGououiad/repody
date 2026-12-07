"""PDF edit history: saves appended after creation, and the text each one changed.

An incremental update alone is context: signing or filling a form appends one. Text or page-count
differences between saved versions send the document to review, with the before and after.
Uses ``pypdfium2`` directly (no ``pdfplumber`` / ``pdfminer.six`` dependency).
"""

from __future__ import annotations

import difflib
import re
from contextlib import closing
from typing import Any

import pypdfium2 as pdfium

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.document import PDFIUM_LOCK

# Amounts, IBAN-like identifiers and numbers of three or more digits.
_AMOUNT_OR_ID_RE = re.compile(
    r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}"
    r"|(?:[€$£¥]|EUR|USD|GBP|CHF)?\s*[+-]?\d{1,3}(?:[.,\s]\d{3})*(?:[.,]\d{2})\b"
    r"|\b\d{3,}\b"
)
_MAX_COMPARED_REVISIONS = 8
_MAX_CHARS_PER_PAGE = 50_000

# Token text and its (start_char, end_char) index range inside the page's textpage.
WordSpan = tuple[str, int, int]
BBox = tuple[float, float, float, float]


def _clamp(value: float, limit: float) -> float:
    return round(min(1.0, max(0.0, value / limit)), 4) if limit > 0 else 0.0


def _extract_page_word_spans(page: pdfium.PdfPage) -> list[WordSpan]:
    """Extract whitespace-delimited words and char-index spans without per-char bbox FFI."""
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
            token = text[start:idx].strip()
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
                                if c_left < left:
                                    left = c_left
                                if c_bottom < bottom:
                                    bottom = c_bottom
                                if c_right > right:
                                    right = c_right
                                if c_top > top:
                                    top = c_top
                            if left <= right and bottom <= top:
                                resolved[(page_idx, start, end)] = (
                                    _clamp(left, width),
                                    _clamp(height - top, height),
                                    _clamp(right, width),
                                    _clamp(height - bottom, height),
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


def _text_change_finding(
    changes: list[dict[str, Any]], *, from_rev: int, to_rev: int, total: int
) -> FraudFinding:
    first = next((c for c in changes if c["amount_or_id"]), changes[0])
    amounts = any(c["amount_or_id"] for c in changes)
    return FraudFinding(
        detector="pdf_revisions",
        tier=1,
        code="PDF_REVISION_AMOUNT_ALTERED" if amounts else "PDF_REVISION_TEXT_ALTERED",
        severity="high",
        signal_class="corroborating",
        signal_family="pdf_revisions",
        confidence=0.9,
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


def _unreadable_revision_finding(unreadable_revs: list[int], total: int) -> FraudFinding:
    return FraudFinding(
        detector="pdf_revisions",
        tier=1,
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
        tier=1,
        code="PDF_INCREMENTAL_UPDATES",
        severity="low",
        signal_class="contextual",
        signal_family="pdf_revisions",
        confidence=0.5,
        title="Saved again after creation",
        detail=f"The PDF has {total} saved versions; no text changes were detected in the comparison.",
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

    if unreadable:
        findings.append(_unreadable_revision_finding(unreadable, total))
    if not findings:
        findings.append(_updates_finding(total))
    return findings
