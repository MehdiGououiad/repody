"""Spatial hotspot-to-field grounding and cross-family co-location elevation."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.ingest import PdfTextBlock

_FIELD_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"\b(closing\s+balance|ending\s+balance|solde\s+final|new\s+balance)\b", re.I),
        "closing_balance",
    ),
    (
        re.compile(r"\b(opening\s+balance|starting\s+balance|solde\s+initial)\b", re.I),
        "opening_balance",
    ),
    (re.compile(r"\b(net\s+pay|net\s+salary|net\s+a\s+payer|take[\s-]home)\b", re.I), "net_pay"),
    (re.compile(r"\b(gross\s+pay|gross\s+salary|salaire\s+brut)\b", re.I), "gross_pay"),
    (
        re.compile(r"\b(total\s+amount|grand\s+total|amount\s+due|montant\s+ttc|total)\b", re.I),
        "total_amount",
    ),
    (re.compile(r"\b(subtotal|sub[\s-]total|montant\s+ht)\b", re.I), "subtotal"),
    (re.compile(r"\b(vat|tva|tax\s+amount|sales\s+tax|tax)\b", re.I), "tax_amount"),
    (re.compile(r"\b(iban)\b", re.I), "iban"),
    (re.compile(r"\b(bic|swift)\b", re.I), "bic"),
    (re.compile(r"\b(balance|solde)\b", re.I), "balance"),
    (re.compile(r"\b(due\s+date|date\s+d'?echeance)\b", re.I), "due_date"),
    (re.compile(r"\b(invoice\s+(?:no|num|number|#)|facture)\b", re.I), "invoice_number"),
    (
        re.compile(r"\b(passport|document\s+(?:no|num|number)|id\s+number)\b", re.I),
        "document_number",
    ),
    (re.compile(r"\b(birth\s+date|date\s+of\s+birth|dob)\b", re.I), "birth_date"),
    (re.compile(r"\b(expiry\s+date|expiration\s+date)\b", re.I), "expiry_date"),
    (re.compile(r"\b(date)\b", re.I), "date"),
)

_CURRENCY_AMOUNT_RE = re.compile(
    r"(?:[$€£]|EUR|USD|GBP|CHF)\s*\d[\d,\.\s]*|\d[\d,\.]*\s*(?:[$€£]|EUR|USD|GBP|CHF)",
    re.I,
)


def _bbox_area(box: tuple[float, float, float, float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _intersection_area(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> float:
    ix1 = max(a[0], b[0])
    iy1 = max(a[1], b[1])
    ix2 = min(a[2], b[2])
    iy2 = min(a[3], b[3])
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    return (ix2 - ix1) * (iy2 - iy1)


def bbox_iou(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> float:
    """Compute Intersection-over-Union (IoU) between two normalized ``(x1, y1, x2, y2)`` boxes."""
    inter = _intersection_area(a, b)
    if inter <= 0.0:
        return 0.0
    union = _bbox_area(a) + _bbox_area(b) - inter
    return inter / union if union > 0.0 else 0.0


def bbox_containment(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> float:
    """Compute containment ratio ``intersection / min(area(a), area(b))``."""
    inter = _intersection_area(a, b)
    if inter <= 0.0:
        return 0.0
    min_area = min(_bbox_area(a), _bbox_area(b))
    return inter / min_area if min_area > 0.0 else 0.0


def _infer_field_path(
    matched_blocks: Sequence[PdfTextBlock],
    page_blocks: Sequence[PdfTextBlock],
) -> str | None:
    """Infer a canonical ``field_path`` from overlapping text blocks and same-row left labels."""
    combined_matched = " ".join(block.text for block in matched_blocks)
    for pattern, canonical in _FIELD_PATTERNS:
        if pattern.search(combined_matched):
            return canonical

    # Check adjacent same-row label text immediately to the left of the matched value block.
    if matched_blocks:
        anchor = matched_blocks[0]
        ay1, ay2 = anchor.bbox[1], anchor.bbox[3]
        ah = max(ay2 - ay1, 1e-4)
        left_labels: list[tuple[float, PdfTextBlock]] = []
        for candidate in page_blocks:
            if candidate is anchor:
                continue
            cy1, cy2 = candidate.bbox[1], candidate.bbox[3]
            v_overlap = max(0.0, min(ay2, cy2) - max(ay1, cy1)) / min(ah, max(cy2 - cy1, 1e-4))
            if v_overlap < 0.45:
                continue
            gap = anchor.bbox[0] - candidate.bbox[2]
            if -0.02 <= gap <= 0.35:
                left_labels.append((max(0.0, gap), candidate))

        left_labels.sort(key=lambda item: item[0])
        label_text = " ".join(blk.text for _gap, blk in left_labels[:2])
        for pattern, canonical in _FIELD_PATTERNS:
            if pattern.search(label_text):
                return canonical

    if _CURRENCY_AMOUNT_RE.search(combined_matched):
        return "amount"
    return None


def _spatially_colocated(
    a: FraudFinding,
    b: FraudFinding,
    *,
    iou_threshold: float = 0.15,
    containment_threshold: float = 0.40,
) -> bool:
    if a.page is not None and b.page is not None and a.page != b.page:
        return False

    # 1. Exact canonical field_path co-location (e.g., Tier-2 math + Tier-3 visual on total_amount).
    if (
        a.field_path
        and b.field_path
        and a.field_path.strip().lower() == b.field_path.strip().lower()
    ):
        return True

    # 2. Spatial bounding-box overlap on the same page.
    if a.page is not None and b.page is not None and a.bbox is not None and b.bbox is not None:
        iou = bbox_iou(a.bbox, b.bbox)
        containment = bbox_containment(a.bbox, b.bbox)
        if iou >= iou_threshold or containment >= containment_threshold:
            return True

    return False


def corroborate_and_elevate(
    findings: list[FraudFinding],
    text_blocks: list[PdfTextBlock],
) -> tuple[list[FraudFinding], bool]:
    """Ground visual hotspots onto Stage-0 PDF text blocks and detect cross-family co-location.

    1. Matches every finding carrying ``(page, bbox)`` against ``text_blocks`` via IoU/containment,
       attaching inferred ``field_path`` and matched text context into ``evidence_data``.
    2. Detects whether ``>= 2`` independent ``signal_family`` non-contextual findings spatially
       co-locate on the same ``(page, bbox)`` or canonical ``field_path``.

    Returns:
        ``(elevated_findings, has_colocation)``.
    """
    if not findings:
        return [], False

    blocks_by_page: dict[int, list[PdfTextBlock]] = {}
    for block in text_blocks:
        blocks_by_page.setdefault(block.page, []).append(block)

    enriched: list[FraudFinding] = []
    for item in findings:
        if item.page is None or item.bbox is None:
            enriched.append(item)
            continue

        page_blocks = blocks_by_page.get(item.page, [])
        scored_matches: list[tuple[float, PdfTextBlock]] = []
        for blk in page_blocks:
            iou = bbox_iou(item.bbox, blk.bbox)
            cont = bbox_containment(item.bbox, blk.bbox)
            if iou >= 0.12 or cont >= 0.35:
                scored_matches.append((iou + cont, blk))

        if not scored_matches:
            enriched.append(item)
            continue

        scored_matches.sort(key=lambda pair: pair[0], reverse=True)
        matched_blocks = [blk for _score, blk in scored_matches[:5]]
        inferred_field = item.field_path or _infer_field_path(matched_blocks, page_blocks)

        evidence_data: dict[str, Any] = dict(item.evidence_data) if item.evidence_data else {}
        evidence_data["matched_text_blocks"] = [
            {
                "text": blk.text,
                "font_name": blk.font_name,
                "font_size": blk.font_size,
                "bbox": list(blk.bbox),
            }
            for blk in matched_blocks
        ]
        evidence_data["colocated_text"] = " ".join(blk.text for blk in matched_blocks)

        updates: dict[str, Any] = {"evidence_data": evidence_data}
        if inferred_field is not None and item.field_path is None:
            updates["field_path"] = inferred_field
        enriched.append(item.model_copy(update=updates))

    # Detect >= 2 independent non-contextual signal families co-located on the same region/field.
    colocated_peers: dict[int, set[str]] = {}
    n = len(enriched)
    for i in range(n):
        fi = enriched[i]
        if fi.signal_class == "contextual":
            continue
        fam_i = (fi.signal_family or "general").strip() or "general"
        for j in range(i + 1, n):
            fj = enriched[j]
            if fj.signal_class == "contextual":
                continue
            fam_j = (fj.signal_family or "general").strip() or "general"
            if fam_i == fam_j:
                continue
            if _spatially_colocated(fi, fj):
                colocated_peers.setdefault(i, set()).add(fam_j)
                colocated_peers.setdefault(j, set()).add(fam_i)

    has_colocation = bool(colocated_peers)
    if not has_colocation:
        return enriched, False

    final_findings: list[FraudFinding] = []
    for idx, item in enumerate(enriched):
        peers = colocated_peers.get(idx)
        if not peers:
            final_findings.append(item)
            continue
        ev = dict(item.evidence_data) if item.evidence_data else {}
        ev["colocated_families"] = sorted(peers)
        final_findings.append(item.model_copy(update={"evidence_data": ev}))

    return final_findings, True
