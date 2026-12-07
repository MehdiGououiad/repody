"""Zero-ML image metadata forensics via Pillow EXIF, PNG text chunks, and embedded XMP."""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta
from typing import Any

import defusedxml.ElementTree as DefusedET
from defusedxml import DefusedXmlException
from PIL import Image

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.pdf_metadata import EDITOR_PRODUCERS

_IMAGE_EDITORS: tuple[str, ...] = (
    *EDITOR_PRODUCERS,
    "canva",
    "paint.net",
    "pixelmator",
    "affinity",
    "snapseed",
    "photopea",
    "lightroom",
)
_EXIF_SOFTWARE = 0x0131
_EXIF_DATETIME = 0x0132
_EXIF_SUB_IFD = 0x8769
_EXIF_DATETIME_ORIGINAL = 0x9003
_MAX_IMAGE_XMP_BYTES = 512_000
_PARADOX_GRACE = timedelta(hours=24)


def _parse_exif_datetime(raw: Any) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip().split("\x00", 1)[0]
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text[:19], fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def _extract_xmp_software(info: dict[Any, Any]) -> list[str]:
    raw_xmp = info.get("xmp") or info.get("XML:com.adobe.xmp")
    if not raw_xmp:
        return []
    payload = raw_xmp.encode("utf-8", errors="ignore") if isinstance(raw_xmp, str) else raw_xmp
    if not isinstance(payload, (bytes, bytearray)) or len(payload) > _MAX_IMAGE_XMP_BYTES:
        return []
    try:
        root = DefusedET.fromstring(bytes(payload), forbid_dtd=True)
    except (DefusedET.ParseError, DefusedXmlException, ValueError):
        return []
    values: list[str] = []
    for elem in root.iter():
        for key, val in elem.attrib.items():
            if (
                key.rsplit("}", 1)[-1] in {"CreatorTool", "softwareAgent", "Producer"}
                and val.strip()
            ):
                values.append(val.strip())
        if (
            elem.tag.rsplit("}", 1)[-1] in {"CreatorTool", "softwareAgent", "Producer"}
            and (elem.text or "").strip()
        ):
            values.append((elem.text or "").strip())
    return values


def analyze_image_metadata(data: bytes) -> list[FraudFinding]:
    """Inspect image EXIF, PNG text chunks and embedded XMP for editor traces and date paradoxes."""
    try:
        with Image.open(io.BytesIO(data)) as img:
            exif = img.getexif()
            info = dict(img.info or {})
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return []

    software_values: list[str] = []
    exif_software = exif.get(_EXIF_SOFTWARE)
    if isinstance(exif_software, str) and exif_software.strip():
        software_values.append(exif_software.strip())
    for key in ("Software", "software", "Creator", "Producer", "Comment"):
        val = info.get(key)
        if isinstance(val, str) and val.strip():
            software_values.append(val.strip())
    software_values.extend(_extract_xmp_software(info))

    findings: list[FraudFinding] = []
    combined = " ".join(software_values).lower()
    matched = sorted({tool for tool in _IMAGE_EDITORS if tool in combined})
    if matched:
        findings.append(
            FraudFinding(
                detector="image_metadata",
                tier=1,
                code="IMAGE_EDITOR_METADATA",
                severity="low",
                signal_class="contextual",
                signal_family="image_metadata",
                confidence=0.6,
                title="Image metadata names an image editor",
                detail=f"Embedded image metadata names {', '.join(matched)}.",
                evidence_data={
                    "kind": "image_editor_metadata",
                    "matched_tools": matched,
                    "software": software_values[:6],
                },
            )
        )

    modified = _parse_exif_datetime(exif.get(_EXIF_DATETIME))
    sub_ifd = exif.get_ifd(_EXIF_SUB_IFD) if hasattr(exif, "get_ifd") else {}
    original = _parse_exif_datetime(
        sub_ifd.get(_EXIF_DATETIME_ORIGINAL) if isinstance(sub_ifd, dict) else None
    )
    if original is not None and modified is not None and modified + _PARADOX_GRACE < original:
        findings.append(
            FraudFinding(
                detector="image_metadata",
                tier=1,
                code="IMAGE_TIMESTAMP_PARADOX",
                severity="medium",
                signal_class="corroborating",
                signal_family="image_metadata",
                confidence=0.8,
                title="Image modification date precedes capture date",
                detail=(
                    f"EXIF DateTime ({modified.isoformat()}) is more than 24 hours earlier than "
                    f"DateTimeOriginal ({original.isoformat()})."
                ),
                evidence_data={
                    "kind": "image_timestamp_paradox",
                    "datetime": modified.isoformat(),
                    "datetime_original": original.isoformat(),
                },
            )
        )
    return findings
