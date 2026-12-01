"""Tier-1 embedded PDF font binary structure and timestamp audit via ``fontTools``."""

from __future__ import annotations

import io
import re
from collections import defaultdict
from typing import Any

import pikepdf
from fontTools.ttLib import TTFont

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.ingest import NormalizedDocument

_SUBSET_RE = re.compile(r"^([A-Z]{6})\+(.+)$")
_FONT_FILE_KEY = "/FontFile"
_FONT_FILE2_KEY = "/FontFile2"
_FONT_FILE3_KEY = "/FontFile3"
_FONT_STREAM_KEYS = (_FONT_FILE_KEY, _FONT_FILE2_KEY, _FONT_FILE3_KEY)
_SFNT_STREAM_KEYS = (_FONT_FILE2_KEY, _FONT_FILE3_KEY)

# Mac epoch (1904-01-01) threshold corresponding roughly to year 1990 (valid real timestamps).
_MIN_VALID_MAC_TIMESTAMP = 2_713_996_800


def _split_subset_font(font_name: str) -> tuple[str | None, str]:
    clean = font_name.lstrip("/").strip()
    match = _SUBSET_RE.match(clean)
    if match:
        return match.group(1), match.group(2)
    return None, clean


def _make_anomaly_row(
    *,
    font_name: str,
    subset_tag: str | None,
    page: int,
    sample_text: str,
) -> dict[str, Any]:
    return {
        "font_name": font_name,
        "subset_tag": subset_tag,
        "embedded": True,
        "page": page,
        "char_count": 0,
        "sample_text": sample_text,
        "baseline_delta_pt": 0.0,
    }


def _record_descriptor_streams(
    descriptor: Any,
    *,
    page_num: int,
    base_font: str,
    subtype: str,
    seen_objgens: set[tuple[int, int]],
    font_streams: list[dict[str, Any]],
) -> None:
    if not isinstance(descriptor, pikepdf.Dictionary):
        return
    for key in _FONT_STREAM_KEYS:
        stream_obj = descriptor.get(key)
        if not isinstance(stream_obj, pikepdf.Stream):
            continue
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


def _inspect_font_dict(
    font_obj: Any,
    page_num: int,
    *,
    seen_objgens: set[tuple[int, int]],
    font_streams: list[dict[str, Any]],
) -> None:
    if not isinstance(font_obj, pikepdf.Dictionary):
        return
    base_font = str(font_obj.get("/BaseFont", "")).lstrip("/")
    subtype = str(font_obj.get("/Subtype", ""))
    _record_descriptor_streams(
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
            _inspect_font_dict(
                desc,
                page_num,
                seen_objgens=seen_objgens,
                font_streams=font_streams,
            )


def _collect_embedded_font_streams(
    pdf: pikepdf.Pdf,
    *,
    max_pages: int,
) -> list[dict[str, Any]]:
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
                seen_objgens=seen_objgens,
                font_streams=font_streams,
            )

    return font_streams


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
            page=page_num,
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
                page=page_num,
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
                page=page_num,
                sample_text=f"unreadable stream ({exc})",
            )
        ]

    # Only attempt SFNT/TTFont parsing for TrueType (/FontFile2) or OpenType-wrapped streams.
    is_sfnt_magic = raw_bytes[:4] in (b"\x00\x01\x00\x00", b"OTTO", b"true", b"ttcf")
    if stream_key == _FONT_FILE3_KEY and not is_sfnt_magic:
        return []

    try:
        tt = TTFont(io.BytesIO(raw_bytes), lazy=True)
    except Exception as exc:
        return [
            _make_anomaly_row(
                font_name=font_name,
                subset_tag=subset_tag,
                page=page_num,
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
                page=page_num,
                sample_text=f"font table audit error ({type(exc).__name__})",
            )
        ]
    finally:
        tt.close()


def _has_divergent_mod_times(entries: list[tuple[str, int, int]]) -> bool:
    if len(entries) < 2:
        return False
    distinct_names = {e[0] for e in entries}
    if len(distinct_names) < 2:
        return False
    mod_vals = [e[2] for e in entries]
    return max(mod_vals) - min(mod_vals) > 86_400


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
                    page=pnum,
                    sample_text=f"divergent internal head.modified={mval}",
                )
            )
    return rows


def analyze_pdf_fonts(
    data: bytes,
    *,
    document: NormalizedDocument | None = None,
    max_pages: int = 10,
) -> list[FraudFinding]:
    """Audit embedded SFNT font binaries and internal timestamps via ``fontTools``."""
    raw = document.raw_bytes if document is not None else data
    if not raw or not raw.lstrip().startswith(b"%PDF-"):
        return []

    try:
        pike_pdf = pikepdf.open(io.BytesIO(raw))
    except Exception:
        return []

    try:
        font_streams = _collect_embedded_font_streams(pike_pdf, max_pages=max_pages)
        anomaly_rows: list[dict[str, Any]] = []
        family_mod_times: dict[str, list[tuple[str, int, int]]] = defaultdict(list)

        for entry in font_streams:
            anomaly_rows.extend(_audit_single_font_stream(entry, family_mod_times))
        anomaly_rows.extend(_collect_divergent_family_timestamp_rows(family_mod_times))
    except Exception:
        return []
    finally:
        pike_pdf.close()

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
                "in embedded font streams."
            ),
            page=first_page,
            evidence_data={
                "kind": "font_anomaly_table",
                "rows": anomaly_rows[:20],
            },
        )
    ]
