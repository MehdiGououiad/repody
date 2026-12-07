"""PDF metadata: the tools that wrote or edited the file, impossible dates, XMP edit history.

Every finding here is context for a reviewer. Genuine documents are often made or re-saved with
these tools, and some generators write odd dates, so none of them sends a document to review.
"""

from __future__ import annotations

import io
import re
import zlib
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import defusedxml.ElementTree as DefusedET
import pikepdf
from defusedxml import DefusedXmlException

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.metadata_dates import parse_iso_datetime, parse_pdf_datetime

# Editors and online re-savers: a document from an issuer is rarely saved with them.
EDITOR_PRODUCERS: tuple[str, ...] = (
    "photoshop",
    "gimp",
    "ilovepdf",
    "sejda",
    "pdfescape",
    "smallpdf",
    "inkscape",
    "libreoffice draw",
    "foxit phantom",
    "foxit pdf editor",
    "phantompdf",
    "nitro",
    "pdf-xchange",
    "pdfelement",
    "sodapdf",
    "dochub",
    "wps",
    "adobe illustrator",
    "adobe indesign",
    "adobe acrobat pro",
    "pdf24",
    "pdftk",
)
_EDIT_ACTIONS = frozenset({"saved", "edited", "converted", "derived"})
_XMP_HISTORY_KEYS = frozenset({"action", "softwareAgent", "when"})
# XMP packets are a few kilobytes; a larger one is not read (a small Flate stream can inflate to GBs).
_MAX_XMP_BYTES = 1_000_000
_ALNUM_RE = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True, slots=True)
class _Metadata:
    producer: str
    creator: str
    xmp_producer: str
    xmp_creator: str
    created: datetime | None
    modified: datetime | None
    xmp_created: datetime | None
    xmp_modified: datetime | None


def _docinfo(pdf: pikepdf.Pdf, key: str) -> str:
    return str(pdf.docinfo[key]).strip() if pdf.docinfo and key in pdf.docinfo else ""


def _read_bounded_xmp_stream(stream: pikepdf.Stream) -> bytes | None:
    """Read an XMP metadata stream with a strict decompressed-size bound against Flate bombs."""
    try:
        declared_len = int(stream.get("/Length", 0))
    except (TypeError, ValueError):
        return None
    if declared_len < 0 or declared_len > _MAX_XMP_BYTES:
        return None
    filt = stream.get("/Filter")
    try:
        raw = bytes(stream.read_raw_bytes())
    except pikepdf.PdfError:
        return None
    if len(raw) > _MAX_XMP_BYTES:
        return None
    if filt is None:
        return raw if raw.strip() else None

    filters: list[str]
    if isinstance(filt, pikepdf.Name):
        filters = [str(filt)]
    elif isinstance(filt, pikepdf.Array):
        filters = [str(item) for item in filt]
    else:
        return None

    if filters == ["/FlateDecode"]:
        try:
            decomp = zlib.decompressobj()
            out = decomp.decompress(raw, _MAX_XMP_BYTES + 1)
            if len(out) > _MAX_XMP_BYTES or decomp.unconsumed_tail:
                return None
            if not decomp.eof:
                out += decomp.flush(max(1, _MAX_XMP_BYTES - len(out) + 1))
            return out if out.strip() and len(out) <= _MAX_XMP_BYTES else None
        except zlib.error:
            return None

    # Any other filter chain: skip safely rather than risking unbounded decompression.
    return None


def _xmp_bytes(pdf: pikepdf.Pdf) -> bytes | None:
    stream = pdf.Root.get("/Metadata")
    if not isinstance(stream, pikepdf.Stream):
        return None
    return _read_bounded_xmp_stream(stream)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _xmp_values(xmp: bytes | None) -> tuple[dict[str, str], list[dict[str, str]]]:
    """The XMP producer, tool and dates, and the ``xmpMM:History`` events (defusedxml)."""
    if not xmp:
        return {}, []
    try:
        root = DefusedET.fromstring(xmp, forbid_dtd=True)
    except (DefusedET.ParseError, DefusedXmlException, ValueError):
        return {}, []
    wanted = {"Producer", "CreatorTool", "CreateDate", "ModifyDate"}
    values: dict[str, str] = {}
    events: list[dict[str, str]] = []
    for elem in root.iter():
        for key, value in elem.attrib.items():
            if _local(key) in wanted and value.strip():
                values.setdefault(_local(key), value.strip())
        name = _local(elem.tag)
        if name in wanted and (elem.text or "").strip():
            values.setdefault(name, (elem.text or "").strip())
        if name == "History":
            events.extend(_history_events(elem))
    return values, events


def _history_events(history: Any) -> list[dict[str, str]]:
    events: list[dict[str, str]] = []
    for item in history.iter():
        if _local(item.tag) != "li":
            continue
        event = {
            _local(k): v.strip() for k, v in item.attrib.items() if _local(k) in _XMP_HISTORY_KEYS
        }
        for child in item:
            if _local(child.tag) in _XMP_HISTORY_KEYS and (child.text or "").strip():
                event[_local(child.tag)] = (child.text or "").strip()
        if event:
            events.append(event)
    return events


def _finding(code: str, title: str, detail: str, evidence: dict[str, Any]) -> FraudFinding:
    return FraudFinding(
        detector="pdf_metadata",
        tier=1,
        code=code,
        severity="low",
        signal_class="contextual",
        signal_family="pdf_metadata",
        confidence=0.5,
        title=title,
        detail=detail,
        evidence_data=evidence,
    )


def _editor_finding(meta: _Metadata) -> FraudFinding | None:
    tools = f"{meta.producer} {meta.creator} {meta.xmp_producer} {meta.xmp_creator}".lower()
    matched = sorted({tool for tool in EDITOR_PRODUCERS if tool in tools})
    if not matched:
        return None
    return _finding(
        "PDF_EDITOR_PRODUCER",
        "Written or re-saved with a PDF or image editor",
        f"The metadata names {', '.join(matched)} "
        f"(Producer {meta.producer or meta.xmp_producer!r}).",
        {
            "kind": "pdf_producer",
            "matched_tools": matched,
            "producer": meta.producer,
            "creator": meta.creator,
            "xmp_producer": meta.xmp_producer,
            "xmp_creator": meta.xmp_creator,
        },
    )


def _date_finding(meta: _Metadata) -> FraudFinding | None:
    pairs = [
        ("DocInfo", meta.created, meta.modified),
        ("XMP", meta.xmp_created, meta.xmp_modified),
    ]
    paradoxes = [
        f"{source} modified {modified.isoformat()} before created {created.isoformat()}"
        for source, created, modified in pairs
        if created and modified and modified < created
    ]
    if not paradoxes:
        return None
    return _finding(
        "PDF_TIMESTAMP_PARADOX",
        "Modification date before the creation date",
        "; ".join(paradoxes) + ".",
        {"kind": "timestamp_paradox", "paradoxes": paradoxes},
    )


def _history_finding(events: list[dict[str, str]]) -> FraudFinding | None:
    agents = sorted({ev["softwareAgent"] for ev in events if ev.get("softwareAgent")})
    edits = [ev for ev in events if ev.get("action", "").lower() in _EDIT_ACTIONS]
    editors = [a for a in agents if any(tool in a.lower() for tool in EDITOR_PRODUCERS)]
    if not editors and len(agents) < 2 and len(edits) < 2:
        return None
    return _finding(
        "PDF_XMP_HISTORY_EDITED",
        "The XMP metadata records editing after creation",
        f"xmpMM:History has {len(events)} event(s) by "
        f"{', '.join(agents[:4]) or 'an unnamed tool'}.",
        {
            "kind": "xmp_history",
            "event_count": len(events),
            "agents": agents[:10],
            "events": events[:10],
        },
    )


def _trailer_id_finding(pdf: pikepdf.Pdf) -> FraudFinding | None:
    trailer_id = pdf.trailer.get("/ID")
    if not isinstance(trailer_id, pikepdf.Array) or len(trailer_id) < 2:
        return None
    try:
        original_id = bytes(trailer_id[0])
        current_id = bytes(trailer_id[1])
    except (TypeError, ValueError):
        return None
    if not original_id or not current_id or original_id == current_id:
        return None
    return _finding(
        "PDF_TRAILER_ID_MISMATCH",
        "PDF trailer ID changed after initial creation",
        "The PDF trailer stores different creation and modification IDs, indicating a re-save.",
        {
            "kind": "trailer_id_mismatch",
            "original_id_hex": original_id.hex()[:64],
            "current_id_hex": current_id.hex()[:64],
        },
    )


def _producer_mismatch_finding(meta: _Metadata) -> FraudFinding | None:
    if not meta.producer or not meta.xmp_producer:
        return None
    doc_norm = "".join(_ALNUM_RE.findall(meta.producer.lower()))
    xmp_norm = "".join(_ALNUM_RE.findall(meta.xmp_producer.lower()))
    if not doc_norm or not xmp_norm or doc_norm in xmp_norm or xmp_norm in doc_norm:
        return None
    return _finding(
        "PDF_METADATA_MISMATCH",
        "DocInfo and XMP report different PDF producers",
        f"DocInfo reports {meta.producer!r} while XMP reports {meta.xmp_producer!r}.",
        {
            "kind": "metadata_mismatch",
            "docinfo_producer": meta.producer,
            "xmp_producer": meta.xmp_producer,
        },
    )


def analyze_pdf_metadata(data: bytes, *, pdf: pikepdf.Pdf | None = None) -> list[FraudFinding]:
    """Context findings from DocInfo, XMP and trailer ID; nothing for an unreadable PDF."""
    if pdf is None:
        try:
            opened = pikepdf.open(io.BytesIO(data))
        except pikepdf.PdfError:
            return []
        cm: Any = opened
        active_pdf = opened
    else:
        cm = nullcontext(pdf)
        active_pdf = pdf

    with cm:
        xmp, events = _xmp_values(_xmp_bytes(active_pdf))
        meta = _Metadata(
            producer=_docinfo(active_pdf, "/Producer"),
            creator=_docinfo(active_pdf, "/Creator"),
            xmp_producer=xmp.get("Producer", ""),
            xmp_creator=xmp.get("CreatorTool", ""),
            created=parse_pdf_datetime(_docinfo(active_pdf, "/CreationDate")),
            modified=parse_pdf_datetime(_docinfo(active_pdf, "/ModDate")),
            xmp_created=parse_iso_datetime(xmp.get("CreateDate", "")),
            xmp_modified=parse_iso_datetime(xmp.get("ModifyDate", "")),
        )
        trailer_finding = _trailer_id_finding(active_pdf)
    candidates = [
        _editor_finding(meta),
        _date_finding(meta),
        _history_finding(events),
        trailer_finding,
        _producer_mismatch_finding(meta),
    ]
    return [finding for finding in candidates if finding is not None]
