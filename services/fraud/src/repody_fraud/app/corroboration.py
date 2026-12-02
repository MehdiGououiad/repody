"""Spatial hotspot-to-field grounding and cross-family co-location elevation."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from itertools import combinations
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

_CURRENCY_PREFIX_RE = re.compile(r"(?:[$€£]|EUR|USD|GBP|CHF)\s*\d[\d,.\s]*", re.I)
_CURRENCY_SUFFIX_RE = re.compile(r"\d[\d,.]*\s*(?:[$€£]|EUR|USD|GBP|CHF)", re.I)


def _is_currency_amount(text: str) -> bool:
    return bool(_CURRENCY_PREFIX_RE.search(text) or _CURRENCY_SUFFIX_RE.search(text))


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


def _match_field_pattern(text: str) -> str | None:
    for pattern, canonical in _FIELD_PATTERNS:
        if pattern.search(text):
            return canonical
    return None


def _collect_left_label_text(
    anchor: PdfTextBlock,
    page_blocks: Sequence[PdfTextBlock],
) -> str:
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
    return " ".join(blk.text for _gap, blk in left_labels[:2])


def _infer_field_path(
    matched_blocks: Sequence[PdfTextBlock],
    page_blocks: Sequence[PdfTextBlock],
) -> str | None:
    """Infer a canonical ``field_path`` from overlapping text blocks and same-row left labels."""
    combined_matched = " ".join(block.text for block in matched_blocks)
    matched = _match_field_pattern(combined_matched)
    if matched is not None:
        return matched

    # Check adjacent same-row label text immediately to the left of the matched value block.
    if matched_blocks:
        label_text = _collect_left_label_text(matched_blocks[0], page_blocks)
        label_match = _match_field_pattern(label_text)
        if label_match is not None:
            return label_match

    if _is_currency_amount(combined_matched):
        return "amount"
    return None


def _spatially_colocated(
    a: FraudFinding,
    b: FraudFinding,
    *,
    pages_by_field: Mapping[str, set[int]],
    iou_threshold: float = 0.15,
    containment_threshold: float = 0.40,
) -> bool:
    if a.page is not None and b.page is not None and a.page != b.page:
        return False

    # A semantic finding without a page can match a field on an unambiguous page.
    field = _canonical_field(a)
    if (
        field
        and field == _canonical_field(b)
        and (a.page == b.page or len(pages_by_field.get(field, ())) <= 1)
    ):
        return True

    # 2. Spatial bounding-box overlap on the same page.
    if a.page is not None and b.page is not None and a.bbox is not None and b.bbox is not None:
        iou = bbox_iou(a.bbox, b.bbox)
        containment = bbox_containment(a.bbox, b.bbox)
        if iou >= iou_threshold or containment >= containment_threshold:
            return True

    return False


def _normalized_family(finding: FraudFinding) -> str:
    return (finding.signal_family or "general").strip() or "general"


def _canonical_field(finding: FraudFinding) -> str:
    return (finding.field_path or "").strip().lower()


def _find_matching_text_blocks(
    bbox: tuple[float, float, float, float],
    page_blocks: Sequence[PdfTextBlock],
) -> list[PdfTextBlock]:
    scored_matches: list[tuple[float, PdfTextBlock]] = []
    for blk in page_blocks:
        iou = bbox_iou(bbox, blk.bbox)
        cont = bbox_containment(bbox, blk.bbox)
        if iou >= 0.12 or cont >= 0.35:
            scored_matches.append((iou + cont, blk))
    scored_matches.sort(key=lambda pair: pair[0], reverse=True)
    return [blk for _score, blk in scored_matches[:5]]


def _ground_finding_to_text_blocks(
    item: FraudFinding,
    page_blocks: Sequence[PdfTextBlock],
) -> FraudFinding:
    if item.page is None or item.bbox is None:
        return item

    matched_blocks = _find_matching_text_blocks(item.bbox, page_blocks)
    if not matched_blocks:
        return item

    inferred_field = item.field_path or _infer_field_path(matched_blocks, page_blocks)
    evidence_data: dict[str, Any] = dict(item.evidence_data or {})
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
    return item.model_copy(update=updates)


def _collect_source_colocations(
    source_findings: Sequence[tuple[int, FraudFinding, str]],
    colocated_peers: dict[int, set[str]],
) -> None:
    pages_by_field: dict[str, set[int]] = {}
    for _, item, _ in source_findings:
        if item.page is not None and (field := _canonical_field(item)):
            pages_by_field.setdefault(field, set()).add(item.page)
    for (i, fi, fam_i), (j, fj, fam_j) in combinations(source_findings, 2):
        if fam_i != fam_j and _spatially_colocated(fi, fj, pages_by_field=pages_by_field):
            colocated_peers.setdefault(i, set()).add(fam_j)
            colocated_peers.setdefault(j, set()).add(fam_i)


def _find_colocated_peers(enriched: Sequence[FraudFinding]) -> dict[int, set[str]]:
    by_source: dict[str, list[tuple[int, FraudFinding, str]]] = {}
    for idx, item in enumerate(enriched):
        if item.source_artifact_id is not None and item.signal_class != "contextual":
            by_source.setdefault(item.source_artifact_id, []).append(
                (idx, item, _normalized_family(item))
            )
    colocated_peers: dict[int, set[str]] = {}
    for source_findings in by_source.values():
        _collect_source_colocations(source_findings, colocated_peers)
    return colocated_peers


def _attach_colocated_families(
    enriched: Sequence[FraudFinding],
    colocated_peers: dict[int, set[str]],
) -> list[FraudFinding]:
    final_findings: list[FraudFinding] = []
    for idx, item in enumerate(enriched):
        peers = colocated_peers.get(idx)
        if not peers:
            final_findings.append(item)
            continue
        ev = dict(item.evidence_data or {})
        ev["colocated_families"] = sorted(peers)
        final_findings.append(item.model_copy(update={"evidence_data": ev}))
    return final_findings


def corroborate_and_elevate(
    findings: list[FraudFinding],
    text_by_source: Mapping[str, Sequence[PdfTextBlock]],
) -> tuple[list[FraudFinding], bool]:
    """Ground visual hotspots onto Stage-0 PDF text blocks and detect cross-family co-location.

    Grounding and corroboration use known source artifacts. Page coordinates and field paths
    from distinct documents describe independent evidence.

    Returns:
        ``(elevated_findings, has_colocation)``.
    """
    if not findings:
        return [], False

    blocks_by_location: dict[tuple[str | None, int | None], list[PdfTextBlock]] = {}
    for source_id, blocks in text_by_source.items():
        for block in blocks:
            blocks_by_location.setdefault((source_id, block.page), []).append(block)

    enriched = [
        _ground_finding_to_text_blocks(
            item,
            blocks_by_location.get((item.source_artifact_id, item.page), []),
        )
        for item in findings
    ]

    # Detect >= 2 independent non-contextual signal families co-located on the same region/field.
    colocated_peers = _find_colocated_peers(enriched)
    if not colocated_peers:
        return enriched, False

    return _attach_colocated_families(enriched, colocated_peers), True
