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
_NUMERIC_TOKEN_RE = re.compile(r"^[€$£¥CHFUSDERGBP+\-.,:/\s]*\d[\d,.'\s:/-]*\d?[€$£¥%]*$")
_FONT_FILE_KEY = "/FontFile"
_FONT_FILE2_KEY = "/FontFile2"
_FONT_FILE3_KEY = "/FontFile3"
_FONT_STREAM_KEYS = (_FONT_FILE_KEY, _FONT_FILE2_KEY, _FONT_FILE3_KEY)
_SFNT_STREAM_KEYS = (_FONT_FILE2_KEY, _FONT_FILE3_KEY)
_TEXT_SHOW_OPS = frozenset({"Tj", "'", '"', "TJ"})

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


def _char_float(ch: dict[str, Any], key: str, default: float = 0.0) -> float:
    raw = ch.get(key)
    return float(raw) if raw else default


def _char_text(ch: dict[str, Any]) -> str:
    return str(ch.get("text") or "")


def _char_font(ch: dict[str, Any]) -> str:
    return str(ch.get("fontname") or "")


def _make_anomaly_row(
    *,
    font_name: str,
    subset_tag: str | None,
    embedded: bool,
    page: int,
    char_count: int,
    sample_text: str,
    baseline_delta_pt: float = 0.0,
) -> dict[str, Any]:
    return {
        "font_name": font_name,
        "subset_tag": subset_tag,
        "embedded": embedded,
        "page": page,
        "char_count": char_count,
        "sample_text": sample_text,
        "baseline_delta_pt": baseline_delta_pt,
    }


def _find_matching_line(
    lines: list[list[dict[str, Any]]],
    top: float,
    size: float,
) -> list[dict[str, Any]] | None:
    for line in reversed(lines[-5:]):
        ref_top = _char_float(line[0], "top")
        ref_size = max(4.0, _char_float(line[0], "size", 10.0))
        tol = max(3.5, min(size, ref_size) * 0.55)
        if abs(top - ref_top) <= tol:
            return line
    return None


def _group_chars_into_lines(chars: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group page characters into horizontal reading lines sorted left-to-right."""
    visible = [ch for ch in chars if _char_text(ch)]
    if not visible:
        return []

    sorted_chars = sorted(
        visible,
        key=lambda c: (round(_char_float(c, "top"), 1), _char_float(c, "x0")),
    )
    lines: list[list[dict[str, Any]]] = []
    for ch in sorted_chars:
        top = _char_float(ch, "top")
        size = max(4.0, _char_float(ch, "size", 10.0))
        target = _find_matching_line(lines, top, size)
        if target is not None:
            target.append(ch)
        else:
            lines.append([ch])

    for line in lines:
        line.sort(key=lambda c: _char_float(c, "x0"))
    return lines


def _has_token_gap(prev: dict[str, Any], ch: dict[str, Any]) -> bool:
    prev_x1 = _char_float(prev, "x1") or _char_float(prev, "x0")
    curr_x0 = _char_float(ch, "x0")
    ref_size = max(4.0, _char_float(prev, "size", 10.0))
    return curr_x0 - prev_x1 > max(2.5, ref_size * 0.4)


def _split_line_into_tokens(line: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Split a sorted line of chars into contiguous whitespace-delimited tokens."""
    tokens: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for ch in line:
        if not _char_text(ch).strip():
            if current:
                tokens.append(current)
                current = []
            continue
        if current and _has_token_gap(current[-1], ch):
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
    x0 = min(_char_float(c, "x0") for c in chars)
    top = min(_char_float(c, "top") for c in chars)
    x1 = max(_char_float(c, "x1", x0) for c in chars)
    bot = max(_char_float(c, "bottom", top) for c in chars)
    return _norm_bbox(x0, top, x1, bot, page_w, page_h)


def _parse_tr_operand(operands: Any, fallback: int) -> int:
    if not operands:
        return fallback
    try:
        return int(operands[0])
    except (TypeError, ValueError):
        return fallback


def _extract_text_show_snippet(op: str, operands: Any) -> str:
    if op == "TJ":
        arr = operands[0]
        if not isinstance(arr, pikepdf.Array):
            return ""
        parts = [str(item) for item in arr if isinstance(item, pikepdf.String)]
        return "".join(parts).strip()
    return str(operands[-1]).strip()


def _maybe_append_tr3_snippet(
    op: str,
    operands: Any,
    current_tr: int,
    invisible_snippets: list[str],
) -> None:
    if current_tr != 3 or op not in _TEXT_SHOW_OPS or not operands:
        return
    snippet = _extract_text_show_snippet(op, operands)
    if snippet:
        invisible_snippets.append(snippet)


def _extract_tr3_text_on_page(pike_page: pikepdf.Page) -> list[str]:
    """Return text snippets emitted while ``Tr 3`` (invisible rendering mode) is active."""
    try:
        instructions = pikepdf.parse_content_stream(pike_page)
    except Exception:
        return []

    tr_stack: list[int] = [0]
    current_tr = 0
    invisible_snippets: list[str] = []

    for operands, operator in instructions:
        op = str(operator)
        if op == "q":
            tr_stack.append(current_tr)
        elif op == "Q" and len(tr_stack) > 1:
            current_tr = tr_stack.pop()
        elif op == "Tr":
            current_tr = _parse_tr_operand(operands, current_tr)
        else:
            _maybe_append_tr3_snippet(op, operands, current_tr, invisible_snippets)
    return invisible_snippets


def _record_descriptor_streams(
    descriptor: Any,
    *,
    page_num: int,
    base_font: str,
    subtype: str,
    seen_objgens: set[tuple[int, int]],
    font_streams: list[dict[str, Any]],
) -> bool:
    if not isinstance(descriptor, pikepdf.Dictionary):
        return False
    has_stream = False
    for key in _FONT_STREAM_KEYS:
        stream_obj = descriptor.get(key)
        if not isinstance(stream_obj, pikepdf.Stream):
            continue
        has_stream = True
        objgen = stream_obj.objgen
        if objgen != (0, 0) and objgen in seen_objgens:
            continue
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
    return has_stream


def _inspect_font_dict(
    font_obj: Any,
    page_num: int,
    *,
    embedded_map: dict[str, bool],
    seen_objgens: set[tuple[int, int]],
    font_streams: list[dict[str, Any]],
) -> bool:
    if not isinstance(font_obj, pikepdf.Dictionary):
        return False
    base_font = str(font_obj.get("/BaseFont", "")).lstrip("/")
    subtype = str(font_obj.get("/Subtype", ""))
    has_stream = _record_descriptor_streams(
        font_obj.get("/FontDescriptor"),
        page_num=page_num,
        base_font=base_font,
        subtype=subtype,
        seen_objgens=seen_objgens,
        font_streams=font_streams,
    )

    descendants = font_obj.get("/DescendantFonts")
    if isinstance(descendants, pikepdf.Array):
        for desc in descendants:
            if _inspect_font_dict(
                desc,
                page_num,
                embedded_map=embedded_map,
                seen_objgens=seen_objgens,
                font_streams=font_streams,
            ):
                has_stream = True

    if base_font:
        embedded_map[base_font] = embedded_map.get(base_font, False) or has_stream
    return has_stream


def _collect_embedded_font_streams(
    pdf: pikepdf.Pdf,
    *,
    max_pages: int,
) -> tuple[dict[str, bool], list[dict[str, Any]]]:
    """Return ``(embedded_map_by_name, fontfile_audit_entries)`` across pages."""
    embedded_map: dict[str, bool] = {}
    font_streams: list[dict[str, Any]] = []
    seen_objgens: set[tuple[int, int]] = set()

    for idx, page in enumerate(list(pdf.pages)[:max_pages], start=1):
        resources = page.get("/Resources")
        if not isinstance(resources, pikepdf.Dictionary):
            continue
        fonts = resources.get("/Font")
        if not isinstance(fonts, pikepdf.Dictionary):
            continue
        for _k, fobj in fonts.items():
            _inspect_font_dict(
                fobj,
                idx,
                embedded_map=embedded_map,
                seen_objgens=seen_objgens,
                font_streams=font_streams,
            )

    return embedded_map, font_streams


def _audit_font_head_table(
    tt: TTFont,
    *,
    font_name: str,
    subset_tag: str | None,
    base_family: str,
    page_num: int,
    family_mod_times: dict[str, list[tuple[str, int, int]]],
) -> dict[str, Any] | None:
    head = tt["head"]
    created = int(getattr(head, "created", 0) or 0)
    modified = int(getattr(head, "modified", 0) or 0)
    if modified >= _MIN_VALID_MAC_TIMESTAMP and base_family:
        family_mod_times[base_family.lower()].append((font_name, page_num, modified))
    if (
        created >= _MIN_VALID_MAC_TIMESTAMP
        and modified >= _MIN_VALID_MAC_TIMESTAMP
        and modified < created
    ):
        return _make_anomaly_row(
            font_name=font_name,
            subset_tag=subset_tag,
            embedded=True,
            page=page_num,
            char_count=0,
            sample_text=f"head.modified ({modified}) < head.created ({created})",
        )
    return None


def _audit_ttfont_tables(
    tt: TTFont,
    *,
    font_name: str,
    subset_tag: str | None,
    base_family: str,
    page_num: int,
    family_mod_times: dict[str, list[tuple[str, int, int]]],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    tables = set(tt.keys())
    missing = sorted({"head", "hhea", "maxp", "hmtx"} - tables)
    has_outlines = ("glyf" in tables and "loca" in tables) or ("CFF " in tables or "CFF2" in tables)
    if missing or not has_outlines:
        reason = f"missing tables: {', '.join(missing)}" if missing else "missing glyph outlines"
        rows.append(
            _make_anomaly_row(
                font_name=font_name,
                subset_tag=subset_tag,
                embedded=True,
                page=page_num,
                char_count=0,
                sample_text=reason,
            )
        )

    if "head" in tables:
        head_row = _audit_font_head_table(
            tt,
            font_name=font_name,
            subset_tag=subset_tag,
            base_family=base_family,
            page_num=page_num,
            family_mod_times=family_mod_times,
        )
        if head_row is not None:
            rows.append(head_row)
    return rows


def _audit_single_font_stream(
    entry: dict[str, Any],
    family_mod_times: dict[str, list[tuple[str, int, int]]],
) -> list[dict[str, Any]]:
    stream_key = entry["stream_key"]
    if stream_key not in _SFNT_STREAM_KEYS:
        return []
    font_name = entry["font_name"] or "unnamed"
    subset_tag, base_family = _split_subset_font(font_name)
    page_num = int(entry["page"])

    try:
        raw_bytes = bytes(entry["stream_obj"].read_bytes())
    except Exception as exc:
        return [
            _make_anomaly_row(
                font_name=font_name,
                subset_tag=subset_tag,
                embedded=True,
                page=page_num,
                char_count=0,
                sample_text=f"unreadable stream ({exc})",
            )
        ]

    # Only attempt SFNT/TTFont parsing for TrueType (/FontFile2) or OpenType-wrapped streams.
    is_sfnt_magic = raw_bytes[:4] in (b"\x00\x01\x00\x00", b"OTTO", b"true", b"ttcf")
    if stream_key == _FONT_FILE3_KEY and not is_sfnt_magic:
        # Raw CFF (Type1C) without SFNT wrapper is valid in PDFs.
        return []

    try:
        tt = TTFont(io.BytesIO(raw_bytes), lazy=True)
    except Exception as exc:
        return [
            _make_anomaly_row(
                font_name=font_name,
                subset_tag=subset_tag,
                embedded=True,
                page=page_num,
                char_count=0,
                sample_text=f"corrupted SFNT font binary ({type(exc).__name__})",
            )
        ]

    try:
        return _audit_ttfont_tables(
            tt,
            font_name=font_name,
            subset_tag=subset_tag,
            base_family=base_family,
            page_num=page_num,
            family_mod_times=family_mod_times,
        )
    except Exception as exc:
        return [
            _make_anomaly_row(
                font_name=font_name,
                subset_tag=subset_tag,
                embedded=True,
                page=page_num,
                char_count=0,
                sample_text=f"font table audit error ({type(exc).__name__})",
            )
        ]
    finally:
        tt.close()


def _collect_divergent_family_timestamp_rows(
    family_mod_times: dict[str, list[tuple[str, int, int]]],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for entries in family_mod_times.values():
        if not _has_divergent_mod_times(entries):
            continue
        for fname, pnum, mval in entries:
            stag, _ = _split_subset_font(fname)
            rows.append(
                _make_anomaly_row(
                    font_name=fname,
                    subset_tag=stag,
                    embedded=True,
                    page=pnum,
                    char_count=0,
                    sample_text=f"divergent internal head.modified={mval}",
                )
            )
    return rows


def _has_divergent_mod_times(entries: list[tuple[str, int, int]]) -> bool:
    if len(entries) < 2:
        return False
    distinct_names = {e[0] for e in entries}
    if len(distinct_names) < 2:
        return False
    mod_vals = [e[2] for e in entries]
    return max(mod_vals) - min(mod_vals) > 86_400


def _audit_embedded_font_binaries(
    font_streams: list[dict[str, Any]],
) -> list[FraudFinding]:
    """Audit embedded TrueType/OpenType ``/FontFile2`` & ``/FontFile3`` binaries via ``fontTools``."""
    anomaly_rows: list[dict[str, Any]] = []
    family_mod_times: dict[str, list[tuple[str, int, int]]] = defaultdict(list)

    for entry in font_streams:
        anomaly_rows.extend(_audit_single_font_stream(entry, family_mod_times))

    # Compare internal font timestamps across distinct subsets of the same base family.
    anomaly_rows.extend(_collect_divergent_family_timestamp_rows(family_mod_times))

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


def _group_chars_by_subset_family(
    chars: list[dict[str, Any]],
) -> dict[str, dict[str, list[dict[str, Any]]]]:
    by_family: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for ch in chars:
        fname = _char_font(ch)
        tag, base = _split_subset_font(fname)
        if tag and base:
            by_family[base.lower()][fname].append(ch)
    return by_family


def _has_multiple_subset_tags(font_groups: dict[str, list[dict[str, Any]]]) -> bool:
    return len({_split_subset_font(fn)[0] for fn in font_groups}) >= 2


def _collect_token_divergence_rows(
    tok: list[dict[str, Any]],
    *,
    page_num: int,
    page_w: float,
    page_h: float,
    embedded_map: dict[str, bool],
) -> tuple[set[str], list[dict[str, Any]], tuple[float, float, float, float] | None]:
    tok_text = "".join(_char_text(c) for c in tok).strip()
    if not _HAS_DIGIT_RE.search(tok_text):
        return set(), [], None

    flagged: set[str] = set()
    rows: list[dict[str, Any]] = []
    first_bbox: tuple[float, float, float, float] | None = None
    for fam, font_groups in _group_chars_by_subset_family(tok).items():
        if not _has_multiple_subset_tags(font_groups):
            continue
        flagged.add(fam)
        first_bbox = first_bbox or _token_bbox(tok, page_w, page_h)
        for fname, fchars in sorted(font_groups.items()):
            tag, _ = _split_subset_font(fname)
            rows.append(
                _make_anomaly_row(
                    font_name=fname,
                    subset_tag=tag,
                    embedded=embedded_map.get(fname, True),
                    page=page_num,
                    char_count=len(fchars),
                    sample_text=tok_text[:64],
                )
            )
    return flagged, rows, first_bbox


def _build_family_span_rows(
    font_groups: dict[str, list[dict[str, Any]]],
    *,
    page_num: int,
    embedded_map: dict[str, bool],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for fname, fchars in sorted(font_groups.items()):
        tag, _ = _split_subset_font(fname)
        sample = "".join(_char_text(c) for c in fchars).strip()[:64]
        rows.append(
            _make_anomaly_row(
                font_name=fname,
                subset_tag=tag,
                embedded=embedded_map.get(fname, True),
                page=page_num,
                char_count=len(fchars),
                sample_text=sample,
            )
        )
    return rows


def _collect_line_divergence_rows(
    line: list[dict[str, Any]],
    *,
    token_flagged_families: set[str],
    page_num: int,
    page_w: float,
    page_h: float,
    embedded_map: dict[str, bool],
) -> tuple[list[dict[str, Any]], tuple[float, float, float, float] | None]:
    rows: list[dict[str, Any]] = []
    first_bbox: tuple[float, float, float, float] | None = None
    for fam, font_groups in _group_chars_by_subset_family(line).items():
        if fam in token_flagged_families or not _has_multiple_subset_tags(font_groups):
            continue
        fam_chars = list(itertools.chain.from_iterable(font_groups.values()))
        first_bbox = first_bbox or _token_bbox(fam_chars, page_w, page_h)
        rows.extend(
            _build_family_span_rows(font_groups, page_num=page_num, embedded_map=embedded_map)
        )
    return rows, first_bbox


def _build_subset_divergence_finding(
    rows: list[dict[str, Any]],
    bbox: tuple[float, float, float, float] | None,
    *,
    page_num: int,
    is_numeric: bool,
) -> FraudFinding:
    if is_numeric:
        severity, confidence = "high", 0.86
        title = "Conflicting font subsets detected on numeric line or amount"
        detail = (
            f"Page {page_num} mixes distinct embedded subset prefixes of the same font "
            f"family on a numeric line/token ({len(rows)} subset spans)."
        )
    else:
        severity, confidence = "medium", 0.72
        title = "Conflicting font subsets detected on the same text line"
        detail = (
            f"Page {page_num} mixes distinct embedded subset prefixes of the same font "
            f"family within a single line ({len(rows)} subset spans)."
        )
    return FraudFinding(
        detector="pdf_fonts",
        tier=1,
        code="FONT_SUBSET_ANOMALY_ON_NUMERIC",
        severity=severity,
        signal_class="corroborating",
        signal_family="pdf_fonts",
        confidence=confidence,
        title=title,
        detail=detail,
        page=page_num,
        bbox=bbox,
        evidence_data={"kind": "font_anomaly_table", "rows": rows[:20]},
    )


def _collect_line_token_divergences(
    line: list[dict[str, Any]],
    *,
    page_num: int,
    page_w: float,
    page_h: float,
    embedded_map: dict[str, bool],
) -> tuple[set[str], list[dict[str, Any]], tuple[float, float, float, float] | None]:
    token_flagged: set[str] = set()
    rows: list[dict[str, Any]] = []
    first_bbox: tuple[float, float, float, float] | None = None
    for tok in _split_line_into_tokens(line):
        flagged, tok_rows, tok_bbox = _collect_token_divergence_rows(
            tok,
            page_num=page_num,
            page_w=page_w,
            page_h=page_h,
            embedded_map=embedded_map,
        )
        token_flagged.update(flagged)
        rows.extend(tok_rows)
        first_bbox = first_bbox or tok_bbox
    return token_flagged, rows, first_bbox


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
        line_text = "".join(_char_text(c) for c in line).strip()
        line_has_digit = bool(_HAS_DIGIT_RE.search(line_text))

        token_flagged, tok_rows, tok_bbox = _collect_line_token_divergences(
            line,
            page_num=page_num,
            page_w=page_w,
            page_h=page_h,
            embedded_map=embedded_map,
        )
        numeric_rows.extend(tok_rows)
        numeric_bbox = numeric_bbox or tok_bbox

        line_rows, line_bbox = _collect_line_divergence_rows(
            line,
            token_flagged_families=token_flagged,
            page_num=page_num,
            page_w=page_w,
            page_h=page_h,
            embedded_map=embedded_map,
        )
        if line_has_digit:
            numeric_rows.extend(line_rows)
            numeric_bbox = numeric_bbox or line_bbox
        else:
            non_numeric_rows.extend(line_rows)
            non_numeric_bbox = non_numeric_bbox or line_bbox

    if numeric_rows:
        return [
            _build_subset_divergence_finding(
                numeric_rows, numeric_bbox, page_num=page_num, is_numeric=True
            )
        ]
    if non_numeric_rows:
        return [
            _build_subset_divergence_finding(
                non_numeric_rows, non_numeric_bbox, page_num=page_num, is_numeric=False
            )
        ]
    return []


def _extract_same_size_digits(
    tok: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], float] | None:
    digit_chars = [c for c in tok if _char_text(c).isdigit()]
    if len(digit_chars) < 3:
        return None
    sizes = [s for c in digit_chars if (s := _char_float(c, "size")) > 0]
    if not sizes:
        return None
    med_size = median(sizes)
    tol = max(0.5, med_size * 0.15)
    same_size = [c for c in digit_chars if abs(_char_float(c, "size") - med_size) <= tol]
    return (same_size, med_size) if len(same_size) >= 3 else None


def _find_baseline_outlier(
    same_size_digits: list[dict[str, Any]],
    med_size: float,
) -> tuple[float, dict[str, Any] | None]:
    med_base = median(_char_float(c, "bottom") for c in same_size_digits)
    upper_bound = max(6.0, med_size * 0.6)
    max_delta = 0.0
    outlier_char: dict[str, Any] | None = None
    for ch in same_size_digits:
        delta = abs(_char_float(ch, "bottom") - med_base)
        if 0.75 <= delta <= upper_bound and delta > max_delta:
            max_delta = delta
            outlier_char = ch
    return max_delta, outlier_char


def _find_kerning_outlier(
    tok: list[dict[str, Any]],
    same_size_digits: list[dict[str, Any]],
    med_size: float,
) -> dict[str, Any] | None:
    overlap_limit = -max(1.2, med_size * 0.22)
    gaps: list[float] = []
    for left_c, right_c in itertools.pairwise(same_size_digits):
        # Only evaluate adjacent characters in the token (not separated by '.' or ',').
        gap = _char_float(right_c, "x0") - _char_float(left_c, "x1")
        if gap < overlap_limit:
            return right_c
        gaps.append(gap)

    if len(gaps) < 3:
        return None

    med_gap = median(gaps)
    gap_tol = max(2.2, med_size * 0.32)
    for idx_g, gap in enumerate(gaps):
        if abs(gap - med_gap) <= gap_tol:
            continue
        # Ensure adjacent in original token (no punctuation between them)
        left_i = tok.index(same_size_digits[idx_g])
        right_i = tok.index(same_size_digits[idx_g + 1])
        if right_i == left_i + 1:
            return same_size_digits[idx_g + 1]
    return None


def _inspect_numeric_token_shift(
    tok: list[dict[str, Any]],
    *,
    page_num: int,
    page_w: float,
    page_h: float,
    embedded_map: dict[str, bool],
) -> tuple[dict[str, Any], tuple[float, float, float, float]] | None:
    tok_text = "".join(_char_text(c) for c in tok).strip()
    if not _NUMERIC_TOKEN_RE.match(tok_text):
        return None
    extracted = _extract_same_size_digits(tok)
    if extracted is None:
        return None
    same_size_digits, med_size = extracted

    max_delta, baseline_outlier = _find_baseline_outlier(same_size_digits, med_size)
    kerning_outlier = _find_kerning_outlier(tok, same_size_digits, med_size)
    outlier_char = kerning_outlier if kerning_outlier is not None else baseline_outlier
    if outlier_char is None:
        return None

    fname = _char_font(outlier_char)
    stag, _ = _split_subset_font(fname)
    row = _make_anomaly_row(
        font_name=fname,
        subset_tag=stag,
        embedded=embedded_map.get(fname, bool(stag)),
        page=page_num,
        char_count=len(same_size_digits),
        sample_text=tok_text[:64],
        baseline_delta_pt=round(max_delta, 2),
    )
    return row, _token_bbox(tok, page_w, page_h)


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
            result = _inspect_numeric_token_shift(
                tok,
                page_num=page_num,
                page_w=page_w,
                page_h=page_h,
                embedded_map=embedded_map,
            )
            if result is None:
                continue
            row, bbox = result
            first_bbox = first_bbox or bbox
            rows.append(row)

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


def _is_subsetted_or_embedded(ch: dict[str, Any], embedded_map: dict[str, bool]) -> bool:
    fname = _char_font(ch)
    tag, _base = _split_subset_font(fname)
    return tag is not None or embedded_map.get(fname, False)


def _count_subsetted_chars(
    page_char_stats: list[tuple[int, float, float, list[dict[str, Any]]]],
    embedded_map: dict[str, bool],
) -> tuple[int, int]:
    non_ws = [
        ch for _p, _pw, _ph, chars in page_char_stats for ch in chars if _char_text(ch).strip()
    ]
    total_subsetted = sum(1 for ch in non_ws if _is_subsetted_or_embedded(ch, embedded_map))
    return len(non_ws), total_subsetted


def _is_unembedded_base14(fname: str, embedded_map: dict[str, bool]) -> bool:
    tag, base = _split_subset_font(fname)
    return tag is None and not embedded_map.get(fname, False) and base.lower() in BASE14_FONTS


def _collect_page_base14_rows(
    page_num: int,
    pw: float,
    ph: float,
    chars: list[dict[str, Any]],
    embedded_map: dict[str, bool],
) -> tuple[list[dict[str, Any]], tuple[float, float, float, float] | None]:
    by_unembedded: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ch in chars:
        if not _char_text(ch).strip():
            continue
        fname = _char_font(ch)
        if _is_unembedded_base14(fname, embedded_map):
            by_unembedded[fname].append(ch)

    rows: list[dict[str, Any]] = []
    first_bbox: tuple[float, float, float, float] | None = None
    for fname, fchars in sorted(by_unembedded.items()):
        sample = "".join(_char_text(c) for c in fchars).strip()
        if not sample:
            continue
        first_bbox = first_bbox or _token_bbox(fchars, pw, ph)
        rows.append(
            _make_anomaly_row(
                font_name=fname,
                subset_tag=None,
                embedded=False,
                page=page_num,
                char_count=len(fchars),
                sample_text=sample[:64],
            )
        )
    return rows, first_bbox


def _detect_base14_injection(
    page_char_stats: list[tuple[int, float, float, list[dict[str, Any]]]],
    embedded_map: dict[str, bool],
) -> list[FraudFinding]:
    """Detect unembedded Base-14 font injection inside an otherwise subsetted institutional PDF."""
    total_chars, total_subsetted_chars = _count_subsetted_chars(page_char_stats, embedded_map)
    # Only trigger when the document is predominantly subsetted/embedded (>= 60% and >= 12 chars).
    if total_chars == 0 or total_subsetted_chars < 12:
        return []
    if total_subsetted_chars / total_chars < 0.60:
        return []

    injected_rows: list[dict[str, Any]] = []
    first_page: int | None = None
    first_bbox: tuple[float, float, float, float] | None = None

    for page_num, pw, ph, chars in page_char_stats:
        page_rows, page_bbox = _collect_page_base14_rows(page_num, pw, ph, chars, embedded_map)
        if not page_rows:
            continue
        if first_page is None:
            first_page = page_num
            first_bbox = page_bbox
        injected_rows.extend(page_rows)

    if first_page is None:
        return []

    has_digit_injection = any(_HAS_DIGIT_RE.search(str(r["sample_text"])) for r in injected_rows)
    severity, confidence = ("high", 0.82) if has_digit_injection else ("medium", 0.70)
    return [
        FraudFinding(
            detector="pdf_fonts",
            tier=1,
            code="FONT_BASE14_INJECTION",
            severity=severity,
            signal_class="corroborating",
            signal_family="pdf_fonts",
            confidence=confidence,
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


def _classify_hidden_chars(
    chars: list[dict[str, Any]],
    rects: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    white_chars: list[dict[str, Any]] = []
    tiny_chars: list[dict[str, Any]] = []
    for ch in chars:
        if not _char_text(ch).strip():
            continue
        if _char_float(ch, "size") <= 0.5:
            tiny_chars.append(ch)
            continue
        if not _is_white_color(ch.get("non_stroking_color")):
            continue
        cbbox = (
            _char_float(ch, "x0"),
            _char_float(ch, "top"),
            _char_float(ch, "x1"),
            _char_float(ch, "bottom"),
        )
        if not _is_dark_rect_behind(cbbox, rects):
            white_chars.append(ch)
    return white_chars, tiny_chars


def _build_hidden_char_group_row(
    group_chars: list[dict[str, Any]],
    *,
    page_num: int,
    page_w: float,
    page_h: float,
    embedded_map: dict[str, bool],
) -> tuple[dict[str, Any], tuple[float, float, float, float]]:
    sample = "".join(_char_text(c) for c in group_chars).strip()[:80]
    fname = _char_font(group_chars[0])
    stag, _ = _split_subset_font(fname)
    row = _make_anomaly_row(
        font_name=fname,
        subset_tag=stag,
        embedded=embedded_map.get(fname, bool(stag)),
        page=page_num,
        char_count=len(group_chars),
        sample_text=sample,
    )
    return row, _token_bbox(group_chars, page_w, page_h)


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
        rows.append(
            _make_anomaly_row(
                font_name="Tr=3",
                subset_tag=None,
                embedded=False,
                page=page_num,
                char_count=sum(len(s) for s in tr3_snippets),
                sample_text=" | ".join(tr3_snippets[:5])[:120],
            )
        )

    white_chars, tiny_chars = _classify_hidden_chars(chars, rects)
    for group_chars, reason in (
        (white_chars, "white-on-white text"),
        (tiny_chars, "sub-0.5pt microscopic text"),
    ):
        if not group_chars:
            continue
        reasons.add(reason)
        row, bbox = _build_hidden_char_group_row(
            group_chars,
            page_num=page_num,
            page_w=page_w,
            page_h=page_h,
            embedded_map=embedded_map,
        )
        first_bbox = first_bbox or bbox
        rows.append(row)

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
