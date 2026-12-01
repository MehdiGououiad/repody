"""Tier-1 embedded PDF image XObject EXIF/XMP provenance and timestamp forensics."""

from __future__ import annotations

import hashlib
import io
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import defusedxml.ElementTree as DefusedET
import exifread
import pikepdf
import structlog

from repody_common.contracts import ArtifactRef, FraudFinding
from repody_fraud.detectors.ingest import (
    EmbeddedImageInfo,
    NormalizedDocument,
    normalize_document,
)

log = structlog.get_logger(__name__)

IMAGE_EDITOR_MARKERS: tuple[str, ...] = (
    "photoshop",
    "gimp",
    "affinity photo",
    "pixelmator",
    "paint.net",
    "snapseed",
    "lightroom",
    "illustrator",
    "indesign",
    "corel photopaint",
    "canva",
    "photopea",
    "stable diffusion",
    "midjourney",
    "dall-e",
)

_EXIF_DATE_RE = re.compile(r"^(\d{4})[:-](\d{2})[:-](\d{2})[ T](\d{2}):(\d{2}):(\d{2})")
_XMP_PACKET_RE = re.compile(rb"<x:xmpmeta\b.*?</x:xmpmeta>", re.DOTALL)
_PDF_DATE_RE = re.compile(r"^(?:D:)?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?")
_XMP_EDITOR_KEYS = frozenset({"CreatorTool", "softwareAgent", "History"})


def _parse_exif_datetime(raw: str) -> datetime | None:
    match = _EXIF_DATE_RE.match(raw.strip())
    if not match:
        return None
    try:
        return datetime(
            int(match.group(1)),
            int(match.group(2)),
            int(match.group(3)),
            int(match.group(4)),
            int(match.group(5)),
            int(match.group(6)),
            tzinfo=UTC,
        )
    except ValueError:
        return None


def _parse_iso_datetime(raw: str) -> datetime | None:
    text = raw.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return _parse_exif_datetime(text)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _extract_pdf_creation_date(pdf_bytes: bytes | None) -> datetime | None:
    if not pdf_bytes or not pdf_bytes.lstrip().startswith(b"%PDF-"):
        return None
    try:
        with pikepdf.open(io.BytesIO(pdf_bytes)) as pdf:
            if not pdf.docinfo or "/CreationDate" not in pdf.docinfo:
                return None
            raw = str(pdf.docinfo["/CreationDate"]).strip()
            match = _PDF_DATE_RE.match(raw)
            if not match:
                return None
            return datetime(
                int(match.group(1)),
                int(match.group(2) or "1"),
                int(match.group(3) or "1"),
                int(match.group(4) or "0"),
                int(match.group(5) or "0"),
                int(match.group(6) or "0"),
                tzinfo=UTC,
            )
    except Exception:
        return None


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _match_editor_markers(value: str, source_tag: str, allowlist: set[str]) -> set[str]:
    low = value.lower()
    return {
        f"{marker} ({source_tag}:{value})"
        for marker in IMAGE_EDITOR_MARKERS
        if marker in low and marker not in allowlist
    }


def _inspect_exif_metadata(
    raw_bytes: bytes,
    pdf_created_at: datetime | None,
    allowlist: set[str],
) -> tuple[set[str], list[str]]:
    try:
        tags = exifread.process_file(io.BytesIO(raw_bytes), details=False, strict=False)
    except Exception:
        return set(), []
    if not tags:
        return set(), []

    matched_editors: set[str] = set()
    paradox_reasons: list[str] = []

    sw_raw = str(tags.get("Image Software", "") or tags.get("Software", "")).strip()
    if sw_raw:
        matched_editors.update(_match_editor_markers(sw_raw, "EXIF", allowlist))

    dt_orig_raw = str(
        tags.get("EXIF DateTimeOriginal", "") or tags.get("EXIF DateTimeDigitized", "")
    ).strip()
    dt_mod_raw = str(tags.get("Image DateTime", "")).strip()
    dt_orig = _parse_exif_datetime(dt_orig_raw) if dt_orig_raw else None
    dt_mod = _parse_exif_datetime(dt_mod_raw) if dt_mod_raw else None

    if dt_orig and dt_mod and dt_mod < dt_orig:
        paradox_reasons.append(
            f"EXIF ModifyDate ({dt_mod.isoformat()}) precedes DateTimeOriginal ({dt_orig.isoformat()})"
        )
    if pdf_created_at and dt_orig and (dt_orig - pdf_created_at).total_seconds() > 86_400:
        paradox_reasons.append(
            f"EXIF DateTimeOriginal ({dt_orig.isoformat()}) post-dates PDF CreationDate ({pdf_created_at.isoformat()})"
        )
    return matched_editors, paradox_reasons


def _iter_xmp_key_values(root: Any) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for elem in root.iter():
        for raw_k, raw_v in elem.attrib.items():
            val = raw_v.strip()
            if val:
                pairs.append((_local_tag(raw_k), val))
        text_val = (elem.text or "").strip()
        if text_val:
            pairs.append((_local_tag(elem.tag), text_val))
    return pairs


def _inspect_xmp_packet(
    raw_bytes: bytes,
    page: int,
    allowlist: set[str],
) -> tuple[set[str], list[str]]:
    xmp_match = _XMP_PACKET_RE.search(raw_bytes)
    if not xmp_match:
        return set(), []

    try:
        root = DefusedET.fromstring(xmp_match.group(0))
    except Exception as exc:
        log.debug("pdf_xobjects_xmp_parse_failed", page=page, error=repr(exc))
        return set(), []

    matched_editors: set[str] = set()
    xmp_create: datetime | None = None
    xmp_modify: datetime | None = None

    for key, val in _iter_xmp_key_values(root):
        if key in _XMP_EDITOR_KEYS:
            matched_editors.update(_match_editor_markers(val, "XMP", allowlist))
        elif key == "CreateDate" and xmp_create is None:
            xmp_create = _parse_iso_datetime(val)
        elif key == "ModifyDate" and xmp_modify is None:
            xmp_modify = _parse_iso_datetime(val)

    paradox_reasons: list[str] = []
    if xmp_create and xmp_modify and xmp_modify < xmp_create:
        paradox_reasons.append(
            f"XMP ModifyDate ({xmp_modify.isoformat()}) precedes CreateDate ({xmp_create.isoformat()})"
        )
    return matched_editors, paradox_reasons


def _inspect_image_exif_and_xmp(
    img: EmbeddedImageInfo,
    *,
    pdf_created_at: datetime | None,
    allowlist: set[str],
) -> list[FraudFinding]:
    """Inspect embedded image EXIF and XMP packets for editors and temporal paradoxes."""
    if not img.raw_bytes:
        return []

    exif_editors, exif_paradoxes = _inspect_exif_metadata(img.raw_bytes, pdf_created_at, allowlist)
    xmp_editors, xmp_paradoxes = _inspect_xmp_packet(img.raw_bytes, img.page, allowlist)

    matched_editors = exif_editors | xmp_editors
    paradox_reasons = exif_paradoxes + xmp_paradoxes
    findings: list[FraudFinding] = []

    if matched_editors:
        sorted_editors = sorted(matched_editors)
        findings.append(
            FraudFinding(
                detector="pdf_xobjects",
                tier=1,
                code="XOBJECT_EXIF_EDITOR_TRACE",
                severity="high",
                signal_class="corroborating",
                signal_family="pdf_xobjects",
                confidence=0.78,
                title="Embedded image XObject contains image-editor metadata trace",
                detail=(
                    f"Page {img.page} image '{img.name or 'embedded'}' carries editor traces: "
                    f"{', '.join(sorted_editors[:5])}."
                ),
                page=img.page,
                bbox=img.bbox,
                evidence_data={
                    "kind": "xobject_metadata",
                    "image_name": img.name,
                    "editors": sorted_editors[:10],
                },
            )
        )

    if paradox_reasons:
        findings.append(
            FraudFinding(
                detector="pdf_xobjects",
                tier=1,
                code="XOBJECT_TEMPORAL_PARADOX",
                severity="high",
                signal_class="corroborating",
                signal_family="pdf_xobjects",
                confidence=0.82,
                title="Embedded image XObject exhibits timestamp paradox",
                detail=(
                    f"Page {img.page} image '{img.name or 'embedded'}': "
                    f"{'; '.join(paradox_reasons)}."
                ),
                page=img.page,
                bbox=img.bbox,
                evidence_data={
                    "kind": "xobject_temporal_paradox",
                    "image_name": img.name,
                    "reasons": paradox_reasons,
                },
            )
        )

    return findings


def analyze_pdf_xobjects(
    source: NormalizedDocument | bytes,
    *,
    max_pages: int = 10,
    allowed_producers: Sequence[str] | None = None,
) -> list[FraudFinding]:
    """Audit embedded PDF image XObjects (reusing Stage 0 extraction) for EXIF/XMP anomalies."""
    if isinstance(source, NormalizedDocument):
        doc = source
    else:
        if not source or not source.lstrip().startswith(b"%PDF-"):
            return []
        ref = ArtifactRef(
            artifact_id="art-inline",
            module="fraud",
            kind="source_document",
            storage_key="inline.pdf",
            sha256=hashlib.sha256(source).hexdigest(),
            mime_type="application/pdf",
            byte_size=len(source),
        )
        doc = normalize_document(ref, source, max_pages=max_pages, dpi=72)

    images = [img for img in doc.embedded_images if img.page <= max_pages]
    if not images:
        return []

    allowlist = {p.strip().lower() for p in (allowed_producers or ()) if p.strip()}
    pdf_created_at = _extract_pdf_creation_date(doc.raw_bytes if doc.is_pdf else None)

    findings: list[FraudFinding] = []
    for img in images:
        findings.extend(
            _inspect_image_exif_and_xmp(
                img,
                pdf_created_at=pdf_created_at,
                allowlist=allowlist,
            )
        )
    return findings
