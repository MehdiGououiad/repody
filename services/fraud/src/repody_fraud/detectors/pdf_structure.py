"""Tier-1 deterministic PDF structure, metadata lineage, incremental update, and graph-hash forensics."""

from __future__ import annotations

import hashlib
import io
import json
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import defusedxml.ElementTree as DefusedET
import pikepdf

from repody_common.contracts import FraudFinding, SignalClass
from repody_fraud.detectors.ingest import extract_pdf_revisions_safe

# High-risk PDF/image editors and online re-savers that strongly indicate post-generation editing.
CORROBORATING_EDITOR_PRODUCERS: tuple[str, ...] = (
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

# Legitimate SMB authoring tools / OS print-to-PDF pipelines: contextual prior only.
CONTEXTUAL_EDITOR_PRODUCERS: tuple[str, ...] = (
    "canva",
    "microsoft word",
    "google docs",
    "libreoffice writer",
    "quartz pdfcontext",
    "apple quartz",
    "skia/pdf",
    "ghostscript",
)

# Backwards-compatible aggregate export.
SUSPICIOUS_PRODUCERS: tuple[str, ...] = (
    *CORROBORATING_EDITOR_PRODUCERS,
    "canva",
)

OVERLAY_SUBTYPES = frozenset({"/FreeText", "/Square", "/Circle", "/Stamp", "/Redact"})

_PDF_DATE_RE = re.compile(
    r"^(?:D:)?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?"
    r"(?:([Zz])|([+-])(\d{2})'?(\d{2})?'?)?$"
)
_SUBSET_PREFIX_RE = re.compile(r"^[A-Z]{6}\+")
_STRICT_INSTITUTIONAL_DOC_TYPES = frozenset({"bank_statement", "payslip", "identity_doc"})
_DATE_DRIFT_TOLERANCE_SECONDS = 120.0


def _docinfo_str(pdf: pikepdf.Pdf, key: str) -> str:
    if not pdf.docinfo or key not in pdf.docinfo:
        return ""
    return str(pdf.docinfo[key]).strip()


def _parse_pdf_date(raw: str) -> datetime | None:
    """Parse ISO 32000 PDF date string ``D:YYYYMMDDHHmmSSOHH'mm'`` into an aware UTC datetime."""
    text = raw.strip()
    if not text:
        return None
    match = _PDF_DATE_RE.match(text)
    if not match:
        return _parse_iso_date(text)
    year = int(match.group(1))
    month = int(match.group(2) or "1")
    day = int(match.group(3) or "1")
    hour = int(match.group(4) or "0")
    minute = int(match.group(5) or "0")
    second = int(match.group(6) or "0")
    tz: timezone = UTC
    if match.group(8):
        sign = 1 if match.group(8) == "+" else -1
        tz_h = int(match.group(9) or "0")
        tz_m = int(match.group(10) or "0")
        tz = timezone(timedelta(hours=sign * tz_h, minutes=sign * tz_m))
    try:
        return datetime(year, month, day, hour, minute, second, tzinfo=tz).astimezone(UTC)
    except ValueError:
        return None


def _parse_iso_date(raw: str) -> datetime | None:
    """Parse an XMP ISO-8601 timestamp string into an aware UTC datetime."""
    text = raw.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _has_javascript(pdf: pikepdf.Pdf) -> bool:
    root = pdf.Root
    if "/OpenAction" in root:
        action = root["/OpenAction"]
        if isinstance(action, pikepdf.Dictionary) and str(action.get("/S", "")) == "/JavaScript":
            return True
    names = root.get("/Names")
    if isinstance(names, pikepdf.Dictionary) and "/JavaScript" in names:
        return True
    return any("/AA" in page.obj for page in pdf.pages)


def _extract_xmp_xml_bytes(pdf: pikepdf.Pdf) -> bytes | None:
    meta_stream = pdf.Root.get("/Metadata")
    if not isinstance(meta_stream, pikepdf.Stream):
        return None
    try:
        raw = bytes(meta_stream.read_bytes())
    except Exception:
        return None
    return raw if raw.strip() else None


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[-1]
    return tag


def _extract_xmp_history_events(xmp_bytes: bytes) -> list[dict[str, str]]:
    """Safely parse ``xmpMM:History`` edit events using ``defusedxml``."""
    try:
        root = DefusedET.fromstring(xmp_bytes)
    except Exception:
        return []

    events: list[dict[str, str]] = []
    for elem in root.iter():
        if _local_tag(elem.tag) != "History":
            continue
        for li in elem.iter():
            if _local_tag(li.tag) != "li":
                continue
            event: dict[str, str] = {}
            for attr_k, attr_v in li.attrib.items():
                key = _local_tag(attr_k)
                if key in ("action", "softwareAgent", "when", "changed", "instanceID"):
                    event[key] = attr_v.strip()
            for child in li:
                key = _local_tag(child.tag)
                if key in ("action", "softwareAgent", "when", "changed", "instanceID"):
                    val = (child.text or "").strip()
                    if val:
                        event[key] = val
            if event:
                events.append(event)
    return events


def _check_xmp_history(pdf: pikepdf.Pdf) -> list[FraudFinding]:
    xmp_bytes = _extract_xmp_xml_bytes(pdf)
    if not xmp_bytes:
        return []
    events = _extract_xmp_history_events(xmp_bytes)
    if not events:
        return []

    agents = sorted({ev["softwareAgent"] for ev in events if ev.get("softwareAgent")})
    actions = [ev.get("action", "").lower() for ev in events]
    suspicious_agents = [
        agent
        for agent in agents
        if any(tool in agent.lower() for tool in CORROBORATING_EDITOR_PRODUCERS)
    ]
    edit_actions = [a for a in actions if a in ("saved", "edited", "converted", "derived")]

    if suspicious_agents or len(agents) >= 2 or len(edit_actions) >= 2:
        severity = "high" if suspicious_agents else "medium"
        confidence = 0.80 if suspicious_agents else 0.70
        return [
            FraudFinding(
                detector="pdf_structure",
                tier=1,
                code="PDF_XMP_HISTORY_EDITED",
                severity=severity,
                signal_class="corroborating",
                signal_family="pdf_structure",
                confidence=confidence,
                title="XMP metadata records post-creation editing history",
                detail=(
                    f"xmpMM:History contains {len(events)} event(s) across "
                    f"{len(agents) or 1} tool(s): {', '.join(agents[:4]) or 'unspecified'}."
                ),
                evidence_data={
                    "kind": "xmp_history",
                    "event_count": len(events),
                    "agents": agents[:10],
                    "suspicious_agents": suspicious_agents[:10],
                    "events": events[:10],
                },
            )
        ]
    return []


def _check_trailer_id(pdf: pikepdf.Pdf) -> list[FraudFinding]:
    trailer_id = pdf.trailer.get("/ID")
    if not isinstance(trailer_id, pikepdf.Array) or len(trailer_id) < 2:
        return []
    try:
        id_orig = bytes(trailer_id[0])
        id_curr = bytes(trailer_id[1])
    except Exception:
        return []
    if id_orig and id_curr and id_orig != id_curr:
        return [
            FraudFinding(
                detector="pdf_structure",
                tier=1,
                code="PDF_TRAILER_ID_MISMATCH",
                severity="medium",
                signal_class="corroborating",
                signal_family="pdf_structure",
                confidence=0.70,
                title="PDF trailer ID indicates post-creation modification",
                detail=(
                    "Trailer /ID[0] (creation fingerprint) differs from /ID[1] "
                    "(last-modified fingerprint), confirming the file was re-saved or edited."
                ),
                evidence_data={
                    "kind": "trailer_id_drift",
                    "id_original_hex": id_orig.hex(),
                    "id_current_hex": id_curr.hex(),
                },
            )
        ]
    return []


def _check_metadata_and_producer(
    pdf: pikepdf.Pdf,
    *,
    document_type: str = "generic",
    allowed_producers: Sequence[str] | None = None,
) -> list[FraudFinding]:
    findings: list[FraudFinding] = []
    info_producer = _docinfo_str(pdf, "/Producer")
    info_creator = _docinfo_str(pdf, "/Creator")
    info_created_raw = _docinfo_str(pdf, "/CreationDate")
    info_mod_raw = _docinfo_str(pdf, "/ModDate")

    with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
        xmp_producer = str(meta.get("pdf:Producer", "") or "").strip()
        xmp_creator = str(meta.get("xmp:CreatorTool", "") or "").strip()
        xmp_created_raw = str(meta.get("xmp:CreateDate", "") or "").strip()
        xmp_mod_raw = str(meta.get("xmp:ModifyDate", "") or "").strip()

    allowlist = {p.strip().lower() for p in (allowed_producers or ()) if p.strip()}
    combined_tools = f"{info_producer} {info_creator} {xmp_producer} {xmp_creator}".lower()

    matched_corroborating = sorted(
        {
            tool
            for tool in CORROBORATING_EDITOR_PRODUCERS
            if tool in combined_tools and tool not in allowlist
        }
    )
    matched_contextual = sorted(
        {
            tool
            for tool in CONTEXTUAL_EDITOR_PRODUCERS
            if tool in combined_tools and tool not in allowlist
        }
    )

    if matched_corroborating:
        findings.append(
            FraudFinding(
                detector="pdf_structure",
                tier=1,
                code="PDF_SUSPICIOUS_PRODUCER",
                severity="high",
                signal_class="corroborating",
                signal_family="pdf_structure",
                confidence=0.78,
                title="PDF created or edited with high-risk tool",
                detail=(
                    f"Authoring metadata references {', '.join(matched_corroborating)} "
                    f"(Producer={info_producer or xmp_producer!r})."
                ),
                evidence_data={
                    "kind": "pdf_producer",
                    "matched_tools": matched_corroborating,
                    "producer_category": "editor_resaver",
                    "info_producer": info_producer,
                    "info_creator": info_creator,
                    "xmp_producer": xmp_producer,
                    "xmp_creator": xmp_creator,
                },
            )
        )
    elif matched_contextual:
        strict_doc = document_type in _STRICT_INSTITUTIONAL_DOC_TYPES
        sig_class: SignalClass = "corroborating" if strict_doc else "contextual"
        findings.append(
            FraudFinding(
                detector="pdf_structure",
                tier=1,
                code="PDF_SUSPICIOUS_PRODUCER",
                severity="medium" if strict_doc else "low",
                signal_class=sig_class,
                signal_family="pdf_structure",
                confidence=0.60 if strict_doc else 0.35,
                title="PDF authored with consumer/desktop editor",
                detail=(
                    f"Authoring metadata references {', '.join(matched_contextual)} "
                    f"(Producer={info_producer or xmp_producer!r})."
                ),
                evidence_data={
                    "kind": "pdf_producer",
                    "matched_tools": matched_contextual,
                    "producer_category": "consumer_authoring",
                    "document_type": document_type,
                    "info_producer": info_producer,
                    "info_creator": info_creator,
                    "xmp_producer": xmp_producer,
                    "xmp_creator": xmp_creator,
                },
            )
        )

    if info_producer and xmp_producer and info_producer.lower() != xmp_producer.lower():
        findings.append(
            FraudFinding(
                detector="pdf_structure",
                tier=1,
                code="PDF_METADATA_MISMATCH",
                severity="high",
                signal_class="corroborating",
                signal_family="pdf_structure",
                confidence=0.82,
                title="DocInfo and XMP metadata mismatch",
                detail=(
                    f"DocInfo /Producer ({info_producer!r}) conflicts with "
                    f"XMP pdf:Producer ({xmp_producer!r})."
                ),
                evidence_data={
                    "kind": "metadata_mismatch",
                    "field": "producer",
                    "docinfo_value": info_producer,
                    "xmp_value": xmp_producer,
                },
            )
        )

    info_created = _parse_pdf_date(info_created_raw)
    info_mod = _parse_pdf_date(info_mod_raw)
    xmp_created = _parse_iso_date(xmp_created_raw)
    xmp_mod = _parse_iso_date(xmp_mod_raw)

    paradox_details: list[str] = []
    if info_created and info_mod and info_mod < info_created:
        paradox_details.append(
            f"DocInfo /ModDate ({info_mod.isoformat()}) precedes /CreationDate ({info_created.isoformat()})"
        )
    if xmp_created and xmp_mod and xmp_mod < xmp_created:
        paradox_details.append(
            f"XMP ModifyDate ({xmp_mod.isoformat()}) precedes CreateDate ({xmp_created.isoformat()})"
        )
    if paradox_details:
        findings.append(
            FraudFinding(
                detector="pdf_structure",
                tier=1,
                code="PDF_TIMESTAMP_PARADOX",
                severity="high",
                signal_class="corroborating",
                signal_family="pdf_structure",
                confidence=0.82,
                title="PDF modification timestamp precedes creation timestamp",
                detail="; ".join(paradox_details) + ".",
                evidence_data={
                    "kind": "timestamp_paradox",
                    "docinfo_creation_date": info_created.isoformat() if info_created else None,
                    "docinfo_mod_date": info_mod.isoformat() if info_mod else None,
                    "xmp_create_date": xmp_created.isoformat() if xmp_created else None,
                    "xmp_modify_date": xmp_mod.isoformat() if xmp_mod else None,
                },
            )
        )

    date_conflicts: list[dict[str, Any]] = []
    if info_created and xmp_created:
        delta = abs((info_created - xmp_created).total_seconds())
        if delta > _DATE_DRIFT_TOLERANCE_SECONDS:
            date_conflicts.append(
                {
                    "field": "CreationDate",
                    "docinfo": info_created.isoformat(),
                    "xmp": xmp_created.isoformat(),
                    "delta_seconds": round(delta, 1),
                }
            )
    if info_mod and xmp_mod:
        delta = abs((info_mod - xmp_mod).total_seconds())
        if delta > _DATE_DRIFT_TOLERANCE_SECONDS:
            date_conflicts.append(
                {
                    "field": "ModDate",
                    "docinfo": info_mod.isoformat(),
                    "xmp": xmp_mod.isoformat(),
                    "delta_seconds": round(delta, 1),
                }
            )
    if date_conflicts:
        summary = "; ".join(
            f"{c['field']} DocInfo={c['docinfo']} vs XMP={c['xmp']}" for c in date_conflicts
        )
        findings.append(
            FraudFinding(
                detector="pdf_structure",
                tier=1,
                code="PDF_METADATA_MISMATCH",
                severity="high",
                signal_class="corroborating",
                signal_family="pdf_structure",
                confidence=0.80,
                title="DocInfo and XMP timestamp contradiction",
                detail=f"DocInfo and XMP date metadata diverge: {summary}.",
                evidence_data={
                    "kind": "metadata_mismatch",
                    "field": "timestamps",
                    "conflicts": date_conflicts,
                },
            )
        )

    return findings


def _find_overlay_pages(pdf: pikepdf.Pdf) -> list[int]:
    pages: list[int] = []
    for idx, page in enumerate(pdf.pages, start=1):
        annots = page.obj.get("/Annots")
        if not isinstance(annots, pikepdf.Array):
            continue
        has_overlay = any(
            isinstance(annot, pikepdf.Dictionary)
            and str(annot.get("/Subtype", "")) in OVERLAY_SUBTYPES
            for annot in annots
        )
        if has_overlay:
            pages.append(idx)
    return pages


def _normalize_font_family(base_font: str) -> str:
    clean = base_font.lstrip("/")
    return _SUBSET_PREFIX_RE.sub("", clean)


def _page_structural_signature(page: pikepdf.Page) -> dict[str, Any]:
    page_keys = sorted(str(k) for k in page.obj if str(k) not in ("/Parent", "/Contents"))
    font_families: list[str] = []
    xobject_types: list[str] = []

    resources = page.get("/Resources")
    if isinstance(resources, pikepdf.Dictionary):
        fonts = resources.get("/Font")
        if isinstance(fonts, pikepdf.Dictionary):
            for _k, fobj in fonts.items():
                if not isinstance(fobj, pikepdf.Dictionary):
                    continue
                subtype = str(fobj.get("/Subtype", ""))
                base = _normalize_font_family(str(fobj.get("/BaseFont", "")))
                font_families.append(f"{subtype}:{base}")
        xobjs = resources.get("/XObject")
        if isinstance(xobjs, pikepdf.Dictionary):
            for _k, xobj in xobjs.items():
                if isinstance(xobj, pikepdf.Stream):
                    subtype = str(xobj.get("/Subtype", ""))
                    flt = xobj.get("/Filter")
                    if isinstance(flt, pikepdf.Array):
                        flt_str = ",".join(str(x) for x in flt)
                    else:
                        flt_str = str(flt or "")
                    xobject_types.append(f"{subtype}:{flt_str}")

    mediabox = page.obj.get("/MediaBox")
    aspect: str | None = None
    if isinstance(mediabox, pikepdf.Array) and len(mediabox) == 4:
        try:
            w = abs(float(mediabox[2]) - float(mediabox[0]))
            h = abs(float(mediabox[3]) - float(mediabox[1]))
            if h > 0:
                aspect = f"{round(w / h, 2):.2f}"
        except (TypeError, ValueError):
            aspect = None

    annots = page.obj.get("/Annots")
    annot_subtypes: list[str] = []
    if isinstance(annots, pikepdf.Array):
        for a in annots:
            if isinstance(a, pikepdf.Dictionary):
                annot_subtypes.append(str(a.get("/Subtype", "")))

    return {
        "keys": page_keys,
        "aspect": aspect,
        "fonts": sorted(font_families),
        "xobjects": sorted(xobject_types),
        "annots": sorted(annot_subtypes),
    }


def compute_pdf_object_graph_hash(data: bytes) -> str | None:
    """Compute a deterministic structural topology SHA-256 hash of a PDF object graph.

    Captures catalog/page dictionary shapes, normalized font families (stripping 6-char
    random subset prefixes), XObject filter pipelines, and page aspect ratios while
    ignoring volatile text contents, timestamps, and object numbers — enabling
    fraud-ring builder and template clustering.
    """
    if not data or not data.lstrip().startswith(b"%PDF-"):
        return None
    try:
        pdf = pikepdf.open(io.BytesIO(data))
    except Exception:
        return None

    try:
        with pdf:
            root_keys = sorted(str(k) for k in pdf.Root)
            info_keys = sorted(str(k) for k in pdf.docinfo) if pdf.docinfo else []
            page_sigs = [_page_structural_signature(page) for page in list(pdf.pages)[:25]]
            skeleton = {
                "pdf_version": str(pdf.pdf_version),
                "page_count": len(pdf.pages),
                "root_keys": root_keys,
                "info_keys": info_keys,
                "has_acroform": "/AcroForm" in pdf.Root,
                "has_metadata": "/Metadata" in pdf.Root,
                "has_struct_tree": "/StructTreeRoot" in pdf.Root,
                "pages": page_sigs,
            }
            canonical = json.dumps(skeleton, sort_keys=True, separators=(",", ":")).encode("utf-8")
            return hashlib.sha256(canonical).hexdigest()
    except Exception:
        return None


def analyze_pdf_structure(
    data: bytes,
    *,
    document_type: str = "generic",
    allowed_producers: Sequence[str] | None = None,
) -> list[FraudFinding]:
    """Inspect PDF incremental revisions, authoring tools, Info/XMP lineage, trailer ID, and JS."""
    findings: list[FraudFinding] = []
    revisions = extract_pdf_revisions_safe(data)
    if len(revisions) > 1:
        strict_doc = document_type in _STRICT_INSTITUTIONAL_DOC_TYPES
        findings.append(
            FraudFinding(
                detector="pdf_structure",
                tier=1,
                code="PDF_INCREMENTAL_UPDATES",
                severity="medium",
                signal_class="corroborating" if strict_doc else "contextual",
                signal_family="pdf_structure",
                confidence=0.60 if strict_doc else 0.45,
                title="Multiple incremental PDF revisions detected",
                detail=f"PDF contains {len(revisions)} %%EOF revision boundaries.",
                evidence_data={
                    "kind": "incremental_revisions",
                    "revision_count": len(revisions),
                },
            )
        )

    try:
        pdf = pikepdf.open(io.BytesIO(data))
    except pikepdf.PdfError as exc:
        findings.append(
            FraudFinding(
                detector="pdf_structure",
                tier=1,
                code="PDF_MALFORMED_STRUCTURE",
                severity="high",
                signal_class="corroborating",
                signal_family="pdf_structure",
                confidence=0.80,
                title="Malformed PDF structure",
                detail=f"pikepdf failed to parse document: {exc}",
            )
        )
        return findings

    with pdf:
        findings.extend(
            _check_metadata_and_producer(
                pdf,
                document_type=document_type,
                allowed_producers=allowed_producers,
            )
        )
        findings.extend(_check_xmp_history(pdf))
        findings.extend(_check_trailer_id(pdf))
        if _has_javascript(pdf):
            findings.append(
                FraudFinding(
                    detector="pdf_structure",
                    tier=1,
                    code="PDF_EMBEDDED_JAVASCRIPT",
                    severity="high",
                    signal_class="hard",
                    signal_family="pdf_structure",
                    confidence=0.95,
                    title="Embedded JavaScript action detected",
                    detail="PDF contains JavaScript actions that should never appear in KYC/invoice scans.",
                )
            )
        overlay_pages = _find_overlay_pages(pdf)
        if overlay_pages:
            findings.append(
                FraudFinding(
                    detector="pdf_structure",
                    tier=1,
                    code="PDF_OVERLAY_ANNOTATION",
                    severity="medium",
                    signal_class="corroborating",
                    signal_family="pdf_structure",
                    confidence=0.72,
                    title="Overlay annotations found on PDF page",
                    detail=f"Annotations of overlay/redaction type found on page(s) {overlay_pages}.",
                    page=overlay_pages[0],
                    evidence_data={
                        "kind": "overlay_annotations",
                        "pages": overlay_pages,
                    },
                )
            )

    return findings
