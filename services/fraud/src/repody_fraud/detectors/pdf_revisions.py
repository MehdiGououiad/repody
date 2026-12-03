"""PDF edit history: saves appended after creation, and the text each one changed.

An incremental update alone is context: signing or filling a form appends one. Text that differs
between two saved versions sends the document to review, with the before and after.
"""

from __future__ import annotations

import difflib
import io
import re
from typing import Any

import pdfplumber
from pdfminer.pdfparser import PDFSyntaxError

from repody_common.contracts import FraudFinding

# Amounts, IBAN-like identifiers and numbers of three or more digits.
_AMOUNT_OR_ID_RE = re.compile(
    r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}"
    r"|(?:[€$£¥]|EUR|USD|GBP|CHF)?\s*[+-]?\d{1,3}(?:[.,\s]\d{3})*(?:[.,]\d{2})\b"
    r"|\b\d{3,}\b"
)
_SIGNATURE_MARKERS = (b"/ByteRange", b"/Type /Sig", b"/Type/Sig", b"/DSS", b"/DocTimeStamp")
_MAX_COMPARED_REVISIONS = 8

Word = tuple[str, tuple[float, float, float, float]]


def _clamp(value: float, limit: float) -> float:
    return round(min(1.0, max(0.0, value / limit)), 4) if limit > 0 else 0.0


def _page_words(revision: bytes, *, max_pages: int) -> list[list[Word]]:
    """Words and their normalized boxes, per page, of one saved version."""
    try:
        with pdfplumber.open(io.BytesIO(revision)) as pdf:
            pages: list[list[Word]] = []
            for page in pdf.pages[:max_pages]:
                width, height = float(page.width or 0), float(page.height or 0)
                pages.append(
                    [
                        (
                            str(w["text"]).strip(),
                            (
                                _clamp(float(w["x0"]), width),
                                _clamp(float(w["top"]), height),
                                _clamp(float(w["x1"]), width),
                                _clamp(float(w["bottom"]), height),
                            ),
                        )
                        for w in page.extract_words() or []
                        if str(w.get("text") or "").strip()
                    ]
                )
            return pages
    except (PDFSyntaxError, ValueError, KeyError, TypeError):
        return []


def _diff(before: list[Word], after: list[Word], page: int) -> list[dict[str, Any]]:
    matcher = difflib.SequenceMatcher(
        a=[w[0] for w in before], b=[w[0] for w in after], autojunk=False
    )
    changes: list[dict[str, Any]] = []
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "equal":
            continue
        old = " ".join(w[0] for w in before[i1:i2])
        new = " ".join(w[0] for w in after[j1:j2])
        anchor = after[j1:j2] or before[i1:i2]
        changes.append(
            {
                "page": page,
                "op": op,
                "before": old,
                "after": new,
                "bbox": list(anchor[0][1]) if anchor else None,
                "amount_or_id": bool(_AMOUNT_OR_ID_RE.search(old) or _AMOUNT_OR_ID_RE.search(new)),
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


def _updates_finding(total: int, signature_only: bool) -> FraudFinding:
    return FraudFinding(
        detector="pdf_revisions",
        tier=1,
        code="PDF_INCREMENTAL_UPDATES",
        severity="low",
        signal_class="contextual",
        signal_family="pdf_revisions",
        confidence=0.5,
        title=(
            "Saved again after creation (signatures only)"
            if signature_only
            else "Saved again after creation"
        ),
        detail=f"The PDF has {total} saved versions; no visible text changed between them.",
        evidence_data={
            "kind": "incremental_revisions",
            "revision_count": total,
            "signature_only": signature_only,
        },
    )


def analyze_pdf_revisions(
    data: bytes, revision_ends: list[int], *, max_pages: int
) -> list[FraudFinding]:
    """Compare the text of the last eight saved versions, two at a time."""
    total = len(revision_ends)
    if total < 2:
        return []
    findings: list[FraudFinding] = []
    signature_only = True
    first = max(0, total - _MAX_COMPARED_REVISIONS)
    prev_bytes = data[: revision_ends[first]]
    prev_words = _page_words(prev_bytes, max_pages=max_pages)
    for index in range(first + 1, total):
        curr_bytes = data[: revision_ends[index]]
        curr_words = _page_words(curr_bytes, max_pages=max_pages)
        delta = curr_bytes[len(prev_bytes) :]
        is_signature = any(marker in delta for marker in _SIGNATURE_MARKERS)
        signature_only &= is_signature
        changes = [
            change
            for page in range(min(len(prev_words), len(curr_words)))
            for change in _diff(prev_words[page], curr_words[page], page + 1)
        ]
        # A signature's visible stamp ("Digitally signed by ...") only adds words.
        if is_signature and all(change["op"] == "insert" for change in changes):
            changes = []
        if changes:
            findings.append(
                _text_change_finding(changes, from_rev=index, to_rev=index + 1, total=total)
            )
        prev_bytes, prev_words = curr_bytes, curr_words
    if not findings:
        findings.append(_updates_finding(total, signature_only))
    return findings
