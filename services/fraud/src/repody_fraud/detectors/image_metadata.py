"""Image forensics via Pillow: EXIF/PNG/XMP context and localized EXIF thumbnail contradiction.

Photo apps that crop and light a picture, and timestamp skew, are strictly ``contextual`` (never
route to review alone, because galleries and time-zone offsets produce frequent false positives).
``IMAGE_PIXEL_EDITOR`` names a program that paints over pixels, and goes to review.

``IMAGE_EXIF_THUMBNAIL_MISMATCH`` is a deterministic contradiction: when an EXIF IFD1 thumbnail
matches the main image's framing and overall luminance after orientation normalization (low median
difference) yet exhibits a strong localized pixel divergence, a region of the main image was
edited without regenerating the embedded thumbnail.
"""

from __future__ import annotations

import io
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from PIL import ExifTags, Image, ImageChops, ImageFilter, ImageOps

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.xmp import parse_xmp

# Programs that paint over pixels. A photo of a document has no reason to pass through one.
_PIXEL_EDITORS: tuple[str, ...] = (
    "photoshop",
    "gimp",
    "paint.net",
    "photopea",
    "pixelmator",
    "affinity photo",
    "canva",
    "adobe illustrator",
    "inkscape",
)
# Programs that crop, turn and light a photo. "Adobe Photoshop Lightroom" is one of these.
_PHOTO_APPS = re.compile(r"(?:photoshop )?lightroom|snapseed")
_EXIF_SOFTWARE = 0x0131
_EXIF_DATETIME = 0x0132
_EXIF_SUB_IFD = 0x8769
_EXIF_DATETIME_ORIGINAL = 0x9003
_EXIF_THUMB_OFFSET = 0x0201
_EXIF_THUMB_LENGTH = 0x0202
_EXIF_TIFF_PREFIX = b"Exif\x00\x00"
_MAX_IMAGE_XMP_BYTES = 512_000
_MAX_THUMBNAIL_BYTES = 256 * 1024
_MIN_THUMB_WIDTH = 64
_MIN_THUMB_HEIGHT = 48
_MAX_ASPECT_DIFF_RATIO = 0.06
_THUMB_MAX_MEDIAN_DIFF = 16
_THUMB_STRONG_DIFF = 55
_THUMB_P99_MIN_DIFF = 70
_THUMB_MIN_CHANGED_FRACTION = 0.003
_THUMB_MAX_CHANGED_FRACTION = 0.35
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
    root = parse_xmp(bytes(payload))
    if root is None:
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


def _extract_exif_thumbnail_bytes(exif: Image.Exif, info: dict[Any, Any]) -> bytes | None:
    """Safely slice the IFD1 JPEG thumbnail from the EXIF APP1 block."""
    raw_exif = info.get("exif")
    if not isinstance(raw_exif, (bytes, bytearray)) or not raw_exif.startswith(_EXIF_TIFF_PREFIX):
        return None
    ifd1 = exif.get_ifd(ExifTags.IFD.IFD1)
    offset = ifd1.get(_EXIF_THUMB_OFFSET)
    length = ifd1.get(_EXIF_THUMB_LENGTH)
    if not isinstance(offset, int) or not isinstance(length, int):
        return None
    if offset < 0 or length <= 0 or length > _MAX_THUMBNAIL_BYTES:
        return None
    start = len(_EXIF_TIFF_PREFIX) + offset
    end = start + length
    if end > len(raw_exif):
        return None
    chunk = bytes(raw_exif[start:end])
    return chunk if chunk.startswith(b"\xff\xd8") else None


def _histogram_percentile(hist: list[int], total: int, fraction: float) -> int:
    target = total * fraction
    seen = 0
    for level, count in enumerate(hist):
        seen += count
        if seen >= target:
            return level
    return 255


def _compare_main_and_thumbnail(
    main_upright: Image.Image, thumb_candidate: Image.Image
) -> tuple[int, int, float, tuple[float, float, float, float] | None] | None:
    """Compare upright main image against one thumbnail orientation candidate.

    Returns ``(median_diff, p99_diff, strong_fraction, norm_bbox)`` or ``None`` if framing
    dimensions do not match closely enough to compare.
    """
    tw, th = thumb_candidate.size
    mw, mh = main_upright.size
    if tw < _MIN_THUMB_WIDTH or th < _MIN_THUMB_HEIGHT or mw <= 0 or mh <= 0:
        return None
    main_aspect = mw / mh
    thumb_aspect = tw / th
    if abs(main_aspect - thumb_aspect) / max(main_aspect, thumb_aspect) > _MAX_ASPECT_DIFF_RATIO:
        return None

    main_l = (
        main_upright.convert("L")
        .resize((tw, th), Image.Resampling.BILINEAR)
        .filter(ImageFilter.GaussianBlur(radius=1))
    )
    thumb_l = thumb_candidate.convert("L").filter(ImageFilter.GaussianBlur(radius=1))
    diff = ImageChops.difference(main_l, thumb_l)
    hist = diff.histogram()
    total = tw * th
    median = _histogram_percentile(hist, total, 0.50)
    p99 = _histogram_percentile(hist, total, 0.99)
    strong_pixels = sum(hist[_THUMB_STRONG_DIFF:])
    strong_fraction = strong_pixels / total
    mask = diff.point([0] * _THUMB_STRONG_DIFF + [255] * (256 - _THUMB_STRONG_DIFF))
    raw_box = mask.getbbox()
    bbox: tuple[float, float, float, float] | None = None
    if raw_box is not None:
        bbox = (
            round(raw_box[0] / tw, 4),
            round(raw_box[1] / th, 4),
            round(raw_box[2] / tw, 4),
            round(raw_box[3] / th, 4),
        )
    return median, p99, strong_fraction, bbox


def _check_exif_thumbnail(
    img: Image.Image, exif: Image.Exif, info: dict[Any, Any]
) -> FraudFinding | None:
    """Detect localized edits that left the embedded EXIF thumbnail unchanged."""
    thumb_bytes = _extract_exif_thumbnail_bytes(exif, info)
    if thumb_bytes is None:
        return None
    try:
        with Image.open(io.BytesIO(thumb_bytes)) as raw_thumb:
            raw_thumb.load()
            upright_thumb = ImageOps.exif_transpose(raw_thumb)
            upright_main = ImageOps.exif_transpose(img)
            candidates = [upright_thumb]
            if upright_thumb.size != raw_thumb.size:
                candidates.append(raw_thumb)
            best: tuple[int, int, float, tuple[float, float, float, float] | None] | None = None
            for cand in candidates:
                stats = _compare_main_and_thumbnail(upright_main, cand)
                if stats is not None and (best is None or stats[0] < best[0]):
                    best = stats
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None

    if best is None:
        return None
    median, p99, strong_fraction, bbox = best
    if (
        median <= _THUMB_MAX_MEDIAN_DIFF
        and p99 >= _THUMB_P99_MIN_DIFF
        and _THUMB_MIN_CHANGED_FRACTION <= strong_fraction <= _THUMB_MAX_CHANGED_FRACTION
        and bbox is not None
    ):
        return FraudFinding(
            detector="image_metadata",
            code="IMAGE_EXIF_THUMBNAIL_MISMATCH",
            severity="high",
            signal_class="hard",
            signal_family="image_forensics",
            confidence=0.90,
            title="Image differs locally from its embedded EXIF thumbnail",
            detail=(
                f"Embedded EXIF thumbnail matches the overall image (median diff {median}) "
                f"but differs sharply in a localized region ({strong_fraction * 100:.1f}% of pixels)."
            ),
            page=1,
            bbox=bbox,
            evidence_data={
                "kind": "exif_thumbnail_mismatch",
                "median_diff": median,
                "p99_diff": p99,
                "changed_fraction": round(strong_fraction, 4),
            },
        )
    return None


def analyze_image_metadata(data: bytes) -> list[FraudFinding]:
    """Inspect image EXIF/PNG/XMP context and localized EXIF thumbnail contradictions."""
    findings: list[FraudFinding] = []
    try:
        with Image.open(io.BytesIO(data)) as img:
            exif = img.getexif()
            info = dict(img.info or {})
            thumb_finding = _check_exif_thumbnail(img, exif, info)
            if thumb_finding is not None:
                findings.append(thumb_finding)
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

    combined = " ".join(software_values).lower()
    photo_apps = sorted(set(_PHOTO_APPS.findall(combined)))
    combined = _PHOTO_APPS.sub(" ", combined)
    pixel_editors = sorted({tool for tool in _PIXEL_EDITORS if tool in combined})
    if pixel_editors:
        findings.append(
            FraudFinding(
                detector="image_metadata",
                code="IMAGE_PIXEL_EDITOR",
                severity="medium",
                signal_class="corroborating",
                signal_family="image_metadata",
                confidence=0.6,
                title="Saved by a program that edits pictures",
                detail=(
                    f"The image says it was saved by {', '.join(pixel_editors)}. "
                    "Compare it with the original document."
                ),
                evidence_data={
                    "kind": "image_editor_metadata",
                    "matched_tools": pixel_editors,
                    "software": software_values[:6],
                },
            )
        )
    if photo_apps:
        findings.append(
            FraudFinding(
                detector="image_metadata",
                code="IMAGE_EDITOR_METADATA",
                severity="low",
                signal_class="contextual",
                signal_family="image_metadata",
                confidence=0.6,
                title="Image metadata names a photo app",
                detail=f"Embedded image metadata names {', '.join(photo_apps)}.",
                evidence_data={
                    "kind": "image_editor_metadata",
                    "matched_tools": photo_apps,
                    "software": software_values[:6],
                },
            )
        )

    modified = _parse_exif_datetime(exif.get(_EXIF_DATETIME))
    original = _parse_exif_datetime(exif.get_ifd(_EXIF_SUB_IFD).get(_EXIF_DATETIME_ORIGINAL))
    if original is not None and modified is not None and modified + _PARADOX_GRACE < original:
        findings.append(
            FraudFinding(
                detector="image_metadata",
                code="IMAGE_TIMESTAMP_PARADOX",
                severity="low",
                signal_class="contextual",
                signal_family="image_metadata",
                confidence=0.55,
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
