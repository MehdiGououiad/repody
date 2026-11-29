"""Tier-1 PDF font, glyph geometry, embedded font binary, and invisible-text forensics."""

from __future__ import annotations

import io
import itertools
import re
from collections import defaultdict
from statistics import median
from typing import Any

import pdfplumber
import pikepdf
from fontTools.ttLib import TTFont

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.ingest import NormalizedDocument

_SUBSET_RE = re.compile(r"^([A-Z]{6})\+(.+)$")
_HAS_DIGIT_RE = re.compile(r"\d")
_NUMERIC_TOKEN_RE = re.compile(r"^[€$£¥CHFUSDEURGBP+\-.,:/\s]*\d[\d,.'\s:/-]*\d?[€$£¥%]*$")

BASE14_FONTS = frozenset(
    {
        "courier",
        "courier-bold",
        "courier-oblique",
        "courier-boldoblique",
        "helvetica",
        "helvetica-bold",
        "helvetica-oblique",
        "helvetica-boldoblique",
        "times-roman",
        "times-bold",
        "times-italic",
        "times-bolditalic",
        "symbol",
        "zapfdingbats",
        "arial",
        "arialmt",
        "timesnewroman",
        "timesnewromanpsmt",
    }
)

# Mac epoch (1904-01-01) threshold corresponding roughly to year 1990 (valid real timestamps).
_MIN_VALID_MAC_TIMESTAMP = 2_713_996_800


def _split_subset_font(font_name: str) -> tuple[str | None, str]:
    clean = font_name.lstrip("/").strip()
    match = _SUBSET_RE.match(clean)
    if match:
        return match.group(1), match.group(2)
    return None, clean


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


def _is_white_color(color: Any) -> bool:
    """Return True when a PDF non-stroking color value renders effectively white."""
    if color is None:
        return False
    if isinstance(color, (int, float)):
        return float(color) >= 0.97
    if isinstance(color, (list, tuple)):
        vals: list[float] = []
        for item in color:
            if isinstance(item, (int, float)):
                vals.append(float(item))
        if len(vals) == 1:
            return vals[0] >= 0.97
        if len(vals) == 3:
            return all(v >= 0.97 for v in vals)
        if len(vals) == 4:
            # CMYK white = (0, 0, 0, 0)
            return all(v <= 0.03 for v in vals)
    return False


def _is_dark_rect_behind(
    char_bbox: tuple[float, float, float, float],
    rects: list[dict[str, Any]],
) -> bool:
    cx0, ctop, cx1, cbot = char_bbox
    cx = (cx0 + cx1) / 2.0
    cy = (ctop + cbot) / 2.0
    for rect in rects:
        if not rect.get("fill"):
            continue
        fill_col = rect.get("non_stroking_color")
        if fill_col is None or _is_white_color(fill_col):
            continue
        rx0 = float(rect.get("x0") or 0.0)
        rx1 = float(rect.get("x1") or 0.0)
        rtop = float(rect.get("top") or 0.0)
        rbot = float(rect.get("bottom") or 0.0)
        if rx0 <= cx <= rx1 and rtop <= cy <= rbot:
            return True
    return False


def _group_chars_into_lines(chars: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group page characters into horizontal reading lines sorted left-to-right."""
    visible = [ch for ch in chars if str(ch.get("text") or "")]
    if not visible:
        return []

    sorted_chars = sorted(
        visible,
        key=lambda c: (round(float(c.get("top") or 0.0), 1), float(c.get("x0") or 0.0)),
    )
    lines: list[list[dict[str, Any]]] = []
    for ch in sorted_chars:
        top = float(ch.get("top") or 0.0)
        size = max(4.0, float(ch.get("size") or 10.0))
        placed = False
        for line in reversed(lines[-5:]):
            ref_top = float(line[0].get("top") or 0.0)
            ref_size = max(4.0, float(line[0].get("size") or 10.0))
            tol = max(3.5, min(size, ref_size) * 0.55)
            if abs(top - ref_top) <= tol:
                line.append(ch)
                placed = True
                break
        if not placed:
            lines.append([ch])

    for line in lines:
        line.sort(key=lambda c: float(c.get("x0") or 0.0))
    return lines


def _split_line_into_tokens(line: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Split a sorted line of chars into contiguous whitespace-delimited tokens."""
    tokens: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for ch in line:
        text = str(ch.get("text") or "")
        if not text.strip():
            if current:
                tokens.append(current)
                current = []
            continue
        if current:
            prev = current[-1]
            prev_x1 = float(prev.get("x1") or prev.get("x0") or 0.0)
            curr_x0 = float(ch.get("x0") or 0.0)
            ref_size = max(4.0, float(prev.get("size") or 10.0))
            if curr_x0 - prev_x1 > max(2.5, ref_size * 0.4):
                tokens.append(current)
                current = [ch]
                continue
        current.append(ch)
    if current:
        tokens.append(current)
    return tokens


def _token_bbox(
    chars: list[dict[str, Any]],
    page_w: float,
    page_h: float,
) -> tuple[float, float, float, float]:
    x0 = min(float(c.get("x0") or 0.0) for c in chars)
    top = min(float(c.get("top") or 0.0) for c in chars)
    x1 = max(float(c.get("x1") or x0) for c in chars)
    bot = max(float(c.get("bottom") or top) for c in chars)
    return _norm_bbox(x0, top, x1, bot, page_w, page_h)


def _extract_tr3_text_on_page(pike_page: pikepdf.Page) -> list[str]:
    """Return text snippets emitted while ``Tr 3`` (invisible rendering mode) is active."""
    tr_stack: list[int] = [0]
    current_tr = 0
    invisible_snippets: list[str] = []

    try:
        instructions = pikepdf.parse_content_stream(pike_page)
    except Exception:
        return []

    for operands, operator in instructions:
        op = str(operator)
        if op == "q":
            tr_stack.append(current_tr)
        elif op == "Q":
            if len(tr_stack) > 1:
                current_tr = tr_stack.pop()
        elif op == "Tr" and operands:
            try:
                current_tr = int(operands[0])
            except (TypeError, ValueError):
                continue
        elif current_tr == 3 and op in ("Tj", "'", '"') and operands:
            snippet = str(operands[-1]).strip()
            if snippet:
                invisible_snippets.append(snippet)
        elif current_tr == 3 and op == "TJ" and operands:
            arr = operands[0]
            if isinstance(arr, pikepdf.Array):
                parts = [str(item) for item in arr if isinstance(item, pikepdf.String)]
                joined = "".join(parts).strip()
                if joined:
                    invisible_snippets.append(joined)
    return invisible_snippets


def _collect_embedded_font_streams(
    pdf: pikepdf.Pdf,
    *,
    max_pages: int,
) -> tuple[dict[str, bool], list[dict[str, Any]]]:
    """Return ``(embedded_map_by_name, fontfile_audit_entries)`` across pages."""
    embedded_map: dict[str, bool] = {}
    font_streams: list[dict[str, Any]] = []
    seen_objgens: set[tuple[int, int]] = set()

    def inspect_font_dict(font_obj: Any, page_num: int) -> bool:
        if not isinstance(font_obj, pikepdf.Dictionary):
            return False
        base_font = str(font_obj.get("/BaseFont", "")).lstrip("/")
        subtype = str(font_obj.get("/Subtype", ""))
        has_stream = False

        descriptor = font_obj.get("/FontDescriptor")
        if isinstance(descriptor, pikepdf.Dictionary):
            for key in ("/FontFile", "/FontFile2", "/FontFile3"):
                stream_obj = descriptor.get(key)
                if isinstance(stream_obj, pikepdf.Stream):
                    has_stream = True
                    objgen = stream_obj.objgen
                    if objgen == (0, 0) or objgen not in seen_objgens:
                        if objgen != (0, 0):
                            seen_objgens.add(objgen)
                        font_streams.append(
                            {
                                "page": page_num,
                                "font_name": base_font,
                                "subtype": subtype,
                                "stream_key": key,
                                "stream_obj": stream_obj,
                            }
                        )

        descendants = font_obj.get("/DescendantFonts")
        if isinstance(descendants, pikepdf.Array):
            for desc in descendants:
                if inspect_font_dict(desc, page_num):
                    has_stream = True

        if base_font:
            embedded_map[base_font] = embedded_map.get(base_font, False) or has_stream
        return has_stream

    for idx, page in enumerate(list(pdf.pages)[:max_pages], start=1):
        resources = page.get("/Resources")
        if not isinstance(resources, pikepdf.Dictionary):
            continue
        fonts = resources.get("/Font")
        if not isinstance(fonts, pikepdf.Dictionary):
            continue
        for _k, fobj in fonts.items():
            inspect_font_dict(fobj, idx)

    return embedded_map, font_streams


def _audit_embedded_font_binaries(
    font_streams: list[dict[str, Any]],
) -> list[FraudFinding]:
    """Audit embedded TrueType/OpenType ``/FontFile2`` & ``/FontFile3`` binaries via ``fontTools``."""
    anomaly_rows: list[dict[str, Any]] = []
    family_mod_times: dict[str, list[tuple[str, int, int]]] = defaultdict(list)

    for entry in font_streams:
        stream_key = entry["stream_key"]
        if stream_key not in ("/FontFile2", "/FontFile3"):
            continue
        font_name = entry["font_name"] or "unnamed"
        subset_tag, base_family = _split_subset_font(font_name)
        page_num = int(entry["page"])

        try:
            raw_bytes = bytes(entry["stream_obj"].read_bytes())
        except Exception as exc:
            anomaly_rows.append(
                {
                    "font_name": font_name,
                    "subset_tag": subset_tag,
                    "embedded": True,
                    "page": page_num,
                    "char_count": 0,
                    "sample_text": f"unreadable stream ({exc})",
                    "baseline_delta_pt": 0.0,
                }
            )
            continue

        # Only attempt SFNT/TTFont parsing for TrueType (/FontFile2) or OpenType-wrapped streams.
        is_sfnt_magic = raw_bytes[:4] in (b"\x00\x01\x00\x00", b"OTTO", b"true", b"ttcf")
        if stream_key == "/FontFile3" and not is_sfnt_magic:
            # Raw CFF (Type1C) without SFNT wrapper is valid in PDFs.
            continue

        try:
            tt = TTFont(io.BytesIO(raw_bytes), lazy=True)
        except Exception as exc:
            anomaly_rows.append(
                {
                    "font_name": font_name,
                    "subset_tag": subset_tag,
                    "embedded": True,
                    "page": page_num,
                    "char_count": 0,
                    "sample_text": f"corrupted SFNT font binary ({type(exc).__name__})",
                    "baseline_delta_pt": 0.0,
                }
            )
            continue

        try:
            tables = set(tt.keys())
            required = {"head", "hhea", "maxp", "hmtx"}
            missing = sorted(required - tables)
            has_outlines = ("glyf" in tables and "loca" in tables) or (
                "CFF " in tables or "CFF2" in tables
            )
            if missing or not has_outlines:
                reason = (
                    f"missing tables: {', '.join(missing)}" if missing else "missing glyph outlines"
                )
                anomaly_rows.append(
                    {
                        "font_name": font_name,
                        "subset_tag": subset_tag,
                        "embedded": True,
                        "page": page_num,
                        "char_count": 0,
                        "sample_text": reason,
                        "baseline_delta_pt": 0.0,
                    }
                )

            if "head" in tables:
                head = tt["head"]
                created = int(getattr(head, "created", 0) or 0)
                modified = int(getattr(head, "modified", 0) or 0)
                if (
                    created >= _MIN_VALID_MAC_TIMESTAMP
                    and modified >= _MIN_VALID_MAC_TIMESTAMP
                    and modified < created
                ):
                    anomaly_rows.append(
                        {
                            "font_name": font_name,
                            "subset_tag": subset_tag,
                            "embedded": True,
                            "page": page_num,
                            "char_count": 0,
                            "sample_text": f"head.modified ({modified}) < head.created ({created})",
                            "baseline_delta_pt": 0.0,
                        }
                    )
                if modified >= _MIN_VALID_MAC_TIMESTAMP and base_family:
                    family_mod_times[base_family.lower()].append((font_name, page_num, modified))
        except Exception as exc:
            anomaly_rows.append(
                {
                    "font_name": font_name,
                    "subset_tag": subset_tag,
                    "embedded": True,
                    "page": page_num,
                    "char_count": 0,
                    "sample_text": f"font table audit error ({type(exc).__name__})",
                    "baseline_delta_pt": 0.0,
                }
            )
        finally:
            tt.close()

    # Compare internal font timestamps across distinct subsets of the same base family.
    for _family, entries in family_mod_times.items():
        if len(entries) < 2:
            continue
        distinct_names = {e[0] for e in entries}
        if len(distinct_names) < 2:
            continue
        mod_vals = [e[2] for e in entries]
        if max(mod_vals) - min(mod_vals) > 86_400:
            for fname, pnum, mval in entries:
                stag, _ = _split_subset_font(fname)
                anomaly_rows.append(
                    {
                        "font_name": fname,
                        "subset_tag": stag,
                        "embedded": True,
                        "page": pnum,
                        "char_count": 0,
                        "sample_text": f"divergent internal head.modified={mval}",
                        "baseline_delta_pt": 0.0,
                    }
                )

    if not anomaly_rows:
        return []

    first_page = int(anomaly_rows[0]["page"])
    return [
        FraudFinding(
            detector="pdf_fonts",
            tier=1,
            code="FONT_BINARY_STRUCTURE_ANOMALY",
            severity="medium",
            signal_class="corroborating",
            signal_family="pdf_fonts",
            confidence=0.74,
            title="Embedded PDF font binary has structural or timestamp anomalies",
            detail=(
                f"fontTools audit detected {len(anomaly_rows)} structural/timestamp anomaly(ies) "
                f"in embedded font streams."
            ),
            page=first_page,
            evidence_data={
                "kind": "font_anomaly_table",
                "rows": anomaly_rows[:20],
            },
        )
    ]


def _detect_subset_divergence(
    lines: list[list[dict[str, Any]]],
    *,
    page_num: int,
    page_w: float,
    page_h: float,
    embedded_map: dict[str, bool],
) -> list[FraudFinding]:
    """Detect divergent font subset prefixes for the same base family on one line/numeric token."""
    numeric_rows: list[dict[str, Any]] = []
    numeric_bbox: tuple[float, float, float, float] | None = None
    non_numeric_rows: list[dict[str, Any]] = []
    non_numeric_bbox: tuple[float, float, float, float] | None = None

    for line in lines:
        family_subsets: dict[str, set[str]] = defaultdict(set)
        family_chars: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for ch in line:
            fname = str(ch.get("fontname") or "")
            tag, base = _split_subset_font(fname)
            if tag and base:
                family_subsets[base.lower()].add(tag)
                family_chars[base.lower()].append(ch)

        line_text = "".join(str(c.get("text") or "") for c in line).strip()
        line_has_digit = bool(_HAS_DIGIT_RE.search(line_text))

        # Check token-level divergence first (highest precision for edited numbers).
        tokens = _split_line_into_tokens(line)
        token_flagged_families: set[str] = set()
        for tok in tokens:
            tok_text = "".join(str(c.get("text") or "") for c in tok).strip()
            if not _HAS_DIGIT_RE.search(tok_text):
                continue
            tok_fams: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
            for ch in tok:
                fname = str(ch.get("fontname") or "")
                tag, base = _split_subset_font(fname)
                if tag and base:
                    tok_fams[base.lower()][fname] += 1
            for fam, font_counts in tok_fams.items():
                tags = {_split_subset_font(fn)[0] for fn in font_counts}
                if len(tags) >= 2:
                    token_flagged_families.add(fam)
                    bbox = _token_bbox(tok, page_w, page_h)
                    if numeric_bbox is None:
                        numeric_bbox = bbox
                    for fname, count in sorted(font_counts.items()):
                        tag, _ = _split_subset_font(fname)
                        numeric_rows.append(
                            {
                                "font_name": fname,
                                "subset_tag": tag,
                                "embedded": embedded_map.get(fname, True),
                                "page": page_num,
                                "char_count": count,
                                "sample_text": tok_text[:64],
                                "baseline_delta_pt": 0.0,
                            }
                        )

        # Line-level divergence for same base family across different subsets.
        for fam, tags in family_subsets.items():
            if len(tags) < 2 or fam in token_flagged_families:
                continue
            fam_chars = family_chars[fam]
            by_font: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for ch in fam_chars:
                by_font[str(ch.get("fontname") or "")].append(ch)
            bbox = _token_bbox(fam_chars, page_w, page_h)
            target_rows = numeric_rows if line_has_digit else non_numeric_rows
            if line_has_digit and numeric_bbox is None:
                numeric_bbox = bbox
            elif not line_has_digit and non_numeric_bbox is None:
                non_numeric_bbox = bbox
            for fname, fchars in sorted(by_font.items()):
                tag, _ = _split_subset_font(fname)
                sample = "".join(str(c.get("text") or "") for c in fchars).strip()[:64]
                target_rows.append(
                    {
                        "font_name": fname,
                        "subset_tag": tag,
                        "embedded": embedded_map.get(fname, True),
                        "page": page_num,
                        "char_count": len(fchars),
                        "sample_text": sample,
                        "baseline_delta_pt": 0.0,
                    }
                )

    findings: list[FraudFinding] = []
    if numeric_rows:
        findings.append(
            FraudFinding(
                detector="pdf_fonts",
                tier=1,
                code="FONT_SUBSET_ANOMALY_ON_NUMERIC",
                severity="high",
                signal_class="corroborating",
                signal_family="pdf_fonts",
                confidence=0.86,
                title="Conflicting font subsets detected on numeric line or amount",
                detail=(
                    f"Page {page_num} mixes distinct embedded subset prefixes of the same font "
                    f"family on a numeric line/token ({len(numeric_rows)} subset spans)."
                ),
                page=page_num,
                bbox=numeric_bbox,
                evidence_data={
                    "kind": "font_anomaly_table",
                    "rows": numeric_rows[:20],
                },
            )
        )
    elif non_numeric_rows:
        findings.append(
            FraudFinding(
                detector="pdf_fonts",
                tier=1,
                code="FONT_SUBSET_ANOMALY_ON_NUMERIC",
                severity="medium",
                signal_class="corroborating",
                signal_family="pdf_fonts",
                confidence=0.72,
                title="Conflicting font subsets detected on the same text line",
                detail=(
                    f"Page {page_num} mixes distinct embedded subset prefixes of the same font "
                    f"family within a single line ({len(non_numeric_rows)} subset spans)."
                ),
                page=page_num,
                bbox=non_numeric_bbox,
                evidence_data={
                    "kind": "font_anomaly_table",
                    "rows": non_numeric_rows[:20],
                },
            )
        )
    return findings


def _detect_baseline_and_kerning_shifts(
    lines: list[list[dict[str, Any]]],
    *,
    page_num: int,
    page_w: float,
    page_h: float,
    embedded_map: dict[str, bool],
) -> list[FraudFinding]:
    """Detect baseline Y-offset and kerning micro-shifts inside numeric tokens/amounts."""
    rows: list[dict[str, Any]] = []
    first_bbox: tuple[float, float, float, float] | None = None

    for line in lines:
        for tok in _split_line_into_tokens(line):
            tok_text = "".join(str(c.get("text") or "") for c in tok).strip()
            if not _NUMERIC_TOKEN_RE.match(tok_text):
                continue
            digit_chars = [c for c in tok if str(c.get("text") or "").isdigit()]
            if len(digit_chars) < 3:
                continue

            sizes = [
                float(c.get("size") or 0.0) for c in digit_chars if float(c.get("size") or 0.0) > 0
            ]
            if not sizes:
                continue
            med_size = median(sizes)
            same_size_digits = [
                c
                for c in digit_chars
                if abs(float(c.get("size") or 0.0) - med_size) <= max(0.5, med_size * 0.15)
            ]
            if len(same_size_digits) < 3:
                continue

            # 1) Baseline Y-offset shift (comparing bottom coordinates of same-size digits).
            baselines = [float(c.get("bottom") or 0.0) for c in same_size_digits]
            med_base = median(baselines)
            max_delta = 0.0
            outlier_char: dict[str, Any] | None = None
            for ch in same_size_digits:
                delta = abs(float(ch.get("bottom") or 0.0) - med_base)
                if 0.75 <= delta <= max(6.0, med_size * 0.6) and delta > max_delta:
                    max_delta = delta
                    outlier_char = ch

            # 2) Horizontal kerning micro-shift inside consecutive digits (overlap or erratic gap).
            kerning_outlier = False
            gaps: list[float] = []
            for left_c, right_c in itertools.pairwise(same_size_digits):
                # Only evaluate adjacent characters in the token (not separated by '.' or ',').
                gap = float(right_c.get("x0") or 0.0) - float(left_c.get("x1") or 0.0)
                if gap < -max(1.2, med_size * 0.22):
                    kerning_outlier = True
                    outlier_char = right_c
                    break
                gaps.append(gap)

            if not kerning_outlier and len(gaps) >= 3:
                med_gap = median(gaps)
                for idx_g, g in enumerate(gaps):
                    if abs(g - med_gap) > max(2.2, med_size * 0.32):
                        # Ensure adjacent in original token (no punctuation between them)
                        left_i = tok.index(same_size_digits[idx_g])
                        right_i = tok.index(same_size_digits[idx_g + 1])
                        if right_i == left_i + 1:
                            kerning_outlier = True
                            outlier_char = same_size_digits[idx_g + 1]
                            break

            if outlier_char is not None and (max_delta >= 0.75 or kerning_outlier):
                fname = str(outlier_char.get("fontname") or "")
                stag, _ = _split_subset_font(fname)
                bbox = _token_bbox(tok, page_w, page_h)
                if first_bbox is None:
                    first_bbox = bbox
                rows.append(
                    {
                        "font_name": fname,
                        "subset_tag": stag,
                        "embedded": embedded_map.get(fname, bool(stag)),
                        "page": page_num,
                        "char_count": len(same_size_digits),
                        "sample_text": tok_text[:64],
                        "baseline_delta_pt": round(max_delta, 2),
                    }
                )

    if not rows:
        return []

    return [
        FraudFinding(
            detector="pdf_fonts",
            tier=1,
            code="FONT_BASELINE_KERNING_ANOMALY",
            severity="medium",
            signal_class="corroborating",
            signal_family="pdf_fonts",
            confidence=0.76,
            title="Baseline or kerning micro-shift detected inside numeric token",
            detail=(
                f"Page {page_num} contains {len(rows)} numeric token(s) with glyph baseline "
                "or inter-digit kerning misalignment consistent with manual digit patching."
            ),
            page=page_num,
            bbox=first_bbox,
            evidence_data={
                "kind": "font_anomaly_table",
                "rows": rows[:20],
            },
        )
    ]


def _detect_base14_injection(
    page_char_stats: list[tuple[int, float, float, list[dict[str, Any]]]],
    embedded_map: dict[str, bool],
) -> list[FraudFinding]:
    """Detect unembedded Base-14 font injection inside an otherwise subsetted institutional PDF."""
    total_subsetted_chars = 0
    total_chars = 0
    injected_rows: list[dict[str, Any]] = []
    first_page: int | None = None
    first_bbox: tuple[float, float, float, float] | None = None

    for _page_num, _pw, _ph, chars in page_char_stats:
        for ch in chars:
            text = str(ch.get("text") or "").strip()
            if not text:
                continue
            total_chars += 1
            fname = str(ch.get("fontname") or "")
            tag, _base = _split_subset_font(fname)
            if tag is not None or embedded_map.get(fname, False):
                total_subsetted_chars += 1

    # Only trigger when the document is predominantly subsetted/embedded (>= 60% and >= 12 chars).
    if total_chars == 0 or total_subsetted_chars < 12:
        return []
    if total_subsetted_chars / total_chars < 0.60:
        return []

    for page_num, pw, ph, chars in page_char_stats:
        by_unembedded: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for ch in chars:
            text = str(ch.get("text") or "").strip()
            if not text:
                continue
            fname = str(ch.get("fontname") or "")
            tag, base = _split_subset_font(fname)
            is_embedded = embedded_map.get(fname, False)
            if tag is None and not is_embedded and base.lower() in BASE14_FONTS:
                by_unembedded[fname].append(ch)

        for fname, fchars in sorted(by_unembedded.items()):
            sample = "".join(str(c.get("text") or "") for c in fchars).strip()
            if not sample:
                continue
            if first_page is None:
                first_page = page_num
                first_bbox = _token_bbox(fchars, pw, ph)
            injected_rows.append(
                {
                    "font_name": fname,
                    "subset_tag": None,
                    "embedded": False,
                    "page": page_num,
                    "char_count": len(fchars),
                    "sample_text": sample[:64],
                    "baseline_delta_pt": 0.0,
                }
            )

    if not injected_rows or first_page is None:
        return []

    has_digit_injection = any(_HAS_DIGIT_RE.search(str(r["sample_text"])) for r in injected_rows)
    return [
        FraudFinding(
            detector="pdf_fonts",
            tier=1,
            code="FONT_BASE14_INJECTION",
            severity="high" if has_digit_injection else "medium",
            signal_class="corroborating",
            signal_family="pdf_fonts",
            confidence=0.82 if has_digit_injection else 0.70,
            title="Unembedded Base-14 font injected into subsetted PDF",
            detail=(
                f"Document predominantly uses embedded/subsetted fonts ({total_subsetted_chars}/"
                f"{total_chars} chars) but injects unembedded standard font(s): "
                f"{', '.join(sorted({str(r['font_name']) for r in injected_rows}))}."
            ),
            page=first_page,
            bbox=first_bbox,
            evidence_data={
                "kind": "font_anomaly_table",
                "rows": injected_rows[:20],
            },
        )
    ]


def _detect_invisible_text(
    page_num: int,
    page_w: float,
    page_h: float,
    chars: list[dict[str, Any]],
    rects: list[dict[str, Any]],
    tr3_snippets: list[str],
    embedded_map: dict[str, bool],
) -> list[FraudFinding]:
    """Detect Tr=3 invisible text, white-on-white hidden text, and 0pt/microscopic text."""
    rows: list[dict[str, Any]] = []
    first_bbox: tuple[float, float, float, float] | None = None
    reasons: set[str] = set()

    if tr3_snippets:
        reasons.add("Tr=3 invisible render mode")
        joined = " | ".join(tr3_snippets[:5])[:120]
        rows.append(
            {
                "font_name": "Tr=3",
                "subset_tag": None,
                "embedded": False,
                "page": page_num,
                "char_count": sum(len(s) for s in tr3_snippets),
                "sample_text": joined,
                "baseline_delta_pt": 0.0,
            }
        )

    white_chars: list[dict[str, Any]] = []
    tiny_chars: list[dict[str, Any]] = []
    for ch in chars:
        text = str(ch.get("text") or "").strip()
        if not text:
            continue
        size = float(ch.get("size") or 0.0)
        if size <= 0.5:
            tiny_chars.append(ch)
            continue
        if _is_white_color(ch.get("non_stroking_color")):
            cbbox = (
                float(ch.get("x0") or 0.0),
                float(ch.get("top") or 0.0),
                float(ch.get("x1") or 0.0),
                float(ch.get("bottom") or 0.0),
            )
            if not _is_dark_rect_behind(cbbox, rects):
                white_chars.append(ch)

    if white_chars:
        reasons.add("white-on-white text")
        sample = "".join(str(c.get("text") or "") for c in white_chars).strip()[:80]
        fname = str(white_chars[0].get("fontname") or "")
        stag, _ = _split_subset_font(fname)
        first_bbox = first_bbox or _token_bbox(white_chars, page_w, page_h)
        rows.append(
            {
                "font_name": fname,
                "subset_tag": stag,
                "embedded": embedded_map.get(fname, bool(stag)),
                "page": page_num,
                "char_count": len(white_chars),
                "sample_text": sample,
                "baseline_delta_pt": 0.0,
            }
        )

    if tiny_chars:
        reasons.add("sub-0.5pt microscopic text")
        sample = "".join(str(c.get("text") or "") for c in tiny_chars).strip()[:80]
        fname = str(tiny_chars[0].get("fontname") or "")
        stag, _ = _split_subset_font(fname)
        first_bbox = first_bbox or _token_bbox(tiny_chars, page_w, page_h)
        rows.append(
            {
                "font_name": fname,
                "subset_tag": stag,
                "embedded": embedded_map.get(fname, bool(stag)),
                "page": page_num,
                "char_count": len(tiny_chars),
                "sample_text": sample,
                "baseline_delta_pt": 0.0,
            }
        )

    if not rows:
        return []

    return [
        FraudFinding(
            detector="pdf_fonts",
            tier=1,
            code="PDF_INVISIBLE_TEXT_INJECTION",
            severity="high",
            signal_class="corroborating",
            signal_family="pdf_fonts",
            confidence=0.84,
            title="Invisible or hidden text layer injection detected",
            detail=(
                f"Page {page_num} contains hidden text ({', '.join(sorted(reasons))}) "
                "invisible to human reviewers."
            ),
            page=page_num,
            bbox=first_bbox,
            evidence_data={
                "kind": "font_anomaly_table",
                "reasons": sorted(reasons),
                "rows": rows[:20],
            },
        )
    ]


def analyze_pdf_fonts(
    data: bytes,
    *,
    document: NormalizedDocument | None = None,
    max_pages: int = 10,
) -> list[FraudFinding]:
    """Run Tier-1 font subset, Base-14 injection, baseline/kerning, fontTools, and invisible-text checks."""
    raw = document.raw_bytes if document is not None else data
    if not raw or not raw.lstrip().startswith(b"%PDF-"):
        return []

    findings: list[FraudFinding] = []
    try:
        pike_pdf = pikepdf.open(io.BytesIO(raw))
    except Exception:
        return []

    try:
        embedded_map, font_streams = _collect_embedded_font_streams(pike_pdf, max_pages=max_pages)
        findings.extend(_audit_embedded_font_binaries(font_streams))

        page_char_stats: list[tuple[int, float, float, list[dict[str, Any]]]] = []
        with pdfplumber.open(io.BytesIO(raw)) as plumber_pdf:
            count = min(len(pike_pdf.pages), len(plumber_pdf.pages), max_pages)
            for idx in range(count):
                page_num = idx + 1
                pike_page = pike_pdf.pages[idx]
                plumber_page = plumber_pdf.pages[idx]
                pw = float(plumber_page.width or 0.0)
                ph = float(plumber_page.height or 0.0)
                chars = list(plumber_page.chars or [])
                rects = list(plumber_page.rects or [])
                page_char_stats.append((page_num, pw, ph, chars))

                lines = _group_chars_into_lines(chars)
                findings.extend(
                    _detect_subset_divergence(
                        lines,
                        page_num=page_num,
                        page_w=pw,
                        page_h=ph,
                        embedded_map=embedded_map,
                    )
                )
                findings.extend(
                    _detect_baseline_and_kerning_shifts(
                        lines,
                        page_num=page_num,
                        page_w=pw,
                        page_h=ph,
                        embedded_map=embedded_map,
                    )
                )

                tr3_snippets = _extract_tr3_text_on_page(pike_page)
                if not tr3_snippets and document is not None:
                    tr3_snippets = [
                        b.text
                        for b in document.pdf_text_blocks
                        if b.page == page_num and b.render_mode == 3 and b.text.strip()
                    ]
                findings.extend(
                    _detect_invisible_text(
                        page_num,
                        pw,
                        ph,
                        chars,
                        rects,
                        tr3_snippets,
                        embedded_map,
                    )
                )

        findings.extend(_detect_base14_injection(page_char_stats, embedded_map))
    except Exception:
        return findings
    finally:
        pike_pdf.close()

    return findings
