"""Tier-1 embedded PDF image XObject forensics (DPI, JPEG Q-tables, EXIF/XMP, ICC profiles)."""

from __future__ import annotations

import hashlib
import io
import re
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

import defusedxml.ElementTree as DefusedET
import exifread
import pdfplumber
import pikepdf
import structlog
from PIL import Image

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.ingest import EmbeddedImageInfo, NormalizedDocument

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


def _extract_jpeg_quantization(raw_bytes: bytes) -> dict[int, tuple[int, ...]] | None:
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            raw_q = getattr(img, "quantization", None)
            if not isinstance(raw_q, dict) or not raw_q:
                return None
            tables: dict[int, tuple[int, ...]] = {}
            for table_id, values in raw_q.items():
                if isinstance(table_id, int):
                    tables[table_id] = tuple(int(v) for v in values)
            return tables or None
    except Exception:
        return None


def _clamp_ratio(value: float, limit: float) -> float:
    if limit <= 0.0:
        return 0.0
    return round(max(0.0, min(1.0, value / limit)), 4)


def _extract_page_placements(
    plumber_page: Any,
) -> dict[str, tuple[tuple[float, float, float, float], float, float]]:
    pw = float(plumber_page.width or 0.0)
    ph = float(plumber_page.height or 0.0)
    placement_by_name: dict[str, tuple[tuple[float, float, float, float], float, float]] = {}
    for meta in plumber_page.images or []:
        name = str(meta.get("name") or "").lstrip("/")
        if not name:
            continue
        x0 = float(meta.get("x0") or 0.0)
        top = float(meta.get("top") or 0.0)
        x1 = float(meta.get("x1") or 0.0)
        bot = float(meta.get("bottom") or 0.0)
        bbox = (
            _clamp_ratio(x0, pw),
            _clamp_ratio(top, ph),
            _clamp_ratio(x1, pw),
            _clamp_ratio(bot, ph),
        )
        placement_by_name[name] = (bbox, abs(x1 - x0), abs(bot - top))
    return placement_by_name


def _hash_icc_bytes(icc_raw: Any) -> str | None:
    if isinstance(icc_raw, bytes) and icc_raw:
        return hashlib.sha256(icc_raw).hexdigest()
    return None


def _extract_pdf_img_icc_hash(pdf_img: Any) -> str | None:
    icc_obj = getattr(pdf_img, "icc", None)
    if icc_obj is None:
        return None
    try:
        to_bytes = getattr(icc_obj, "tobytes", None)
        if callable(to_bytes):
            return _hash_icc_bytes(to_bytes())
    except Exception:
        return None
    return None


def _decode_xobject_stream(
    raw_obj: pikepdf.Stream,
    pdf_img: Any,
    filters: list[str],
    icc_hash: str | None,
) -> tuple[bytes, str, dict[int, tuple[int, ...]] | None, str | None]:
    if filters == ["/DCTDecode"]:
        raw_bytes = bytes(raw_obj.read_raw_bytes())
        quant_tables = _extract_jpeg_quantization(raw_bytes)
        if icc_hash is None:
            with Image.open(io.BytesIO(raw_bytes)) as pil_img:
                icc_hash = _hash_icc_bytes(pil_img.info.get("icc_profile"))
        return raw_bytes, "image/jpeg", quant_tables, icc_hash

    if filters == ["/JPXDecode"]:
        return bytes(raw_obj.read_raw_bytes()), "image/jp2", None, icc_hash

    pil_img = pdf_img.as_pil_image()
    buf = io.BytesIO()
    pil_img.save(buf, format="PNG")
    if icc_hash is None:
        icc_hash = _hash_icc_bytes(pil_img.info.get("icc_profile"))
    return buf.getvalue(), "image/png", None, icc_hash


def _compute_placement_dpi(
    width: int,
    height: int,
    placement: tuple[tuple[float, float, float, float], float, float] | None,
) -> tuple[tuple[float, float, float, float] | None, float | None]:
    if placement is None:
        return None, None
    bbox, disp_w, disp_h = placement
    if disp_w <= 0.0 or disp_h <= 0.0:
        return bbox, None
    dpi_x = width / (disp_w / 72.0)
    dpi_y = height / (disp_h / 72.0)
    return bbox, round((dpi_x + dpi_y) / 2.0, 2)


def _extract_single_xobject(
    page_num: int,
    key: Any,
    raw_obj: Any,
    placement_by_name: dict[str, tuple[tuple[float, float, float, float], float, float]],
) -> EmbeddedImageInfo | None:
    clean_name = str(key).lstrip("/")
    if not isinstance(raw_obj, pikepdf.Stream):
        return None
    try:
        pdf_img = pikepdf.PdfImage(raw_obj)
        width = int(pdf_img.width)
        height = int(pdf_img.height)
        filters = [str(f) for f in pdf_img.filters]
    except Exception as exc:
        log.debug("pdf_xobjects_header_failed", page=page_num, name=clean_name, error=repr(exc))
        return None

    icc_hash = _extract_pdf_img_icc_hash(pdf_img)
    try:
        raw_bytes, mime_type, quant_tables, icc_hash = _decode_xobject_stream(
            raw_obj, pdf_img, filters, icc_hash
        )
    except Exception as exc:
        log.debug("pdf_xobjects_decode_failed", page=page_num, name=clean_name, error=repr(exc))
        return None

    bbox, eff_dpi = _compute_placement_dpi(width, height, placement_by_name.get(clean_name))
    return EmbeddedImageInfo(
        page=page_num,
        raw_bytes=raw_bytes,
        mime_type=mime_type,
        width=width,
        height=height,
        effective_dpi=eff_dpi,
        quantization_tables=quant_tables,
        icc_profile_hash=icc_hash,
        bbox=bbox,
        name=clean_name,
    )


def _extract_page_xobjects(
    page_num: int,
    pike_page: pikepdf.Page,
    plumber_page: Any,
) -> list[EmbeddedImageInfo]:
    placement_by_name = _extract_page_placements(plumber_page)
    try:
        page_images = pike_page.get_images()
    except Exception as exc:
        log.debug("pdf_xobjects_get_images_failed", page=page_num, error=repr(exc))
        return []

    page_results: list[EmbeddedImageInfo] = []
    for key, raw_obj in page_images.items():
        info = _extract_single_xobject(page_num, key, raw_obj, placement_by_name)
        if info is not None:
            page_results.append(info)
    return page_results


def _extract_xobjects_from_pdf(data: bytes, *, max_pages: int) -> list[EmbeddedImageInfo]:
    """Fallback extraction of embedded image XObjects directly via ``pikepdf.PdfImage``."""
    results: list[EmbeddedImageInfo] = []
    if not data or not data.lstrip().startswith(b"%PDF-"):
        return results

    try:
        pike_pdf = pikepdf.open(io.BytesIO(data))
    except Exception:
        return results

    try:
        with pdfplumber.open(io.BytesIO(data)) as plumber_pdf:
            count = min(len(pike_pdf.pages), len(plumber_pdf.pages), max_pages)
            for idx in range(count):
                results.extend(
                    _extract_page_xobjects(idx + 1, pike_pdf.pages[idx], plumber_pdf.pages[idx])
                )
    except Exception:
        return results
    finally:
        pike_pdf.close()

    return results


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _match_editor_markers(value: str, source_tag: str) -> set[str]:
    low = value.lower()
    return {f"{marker} ({source_tag}:{value})" for marker in IMAGE_EDITOR_MARKERS if marker in low}


def _inspect_exif_metadata(
    raw_bytes: bytes,
    pdf_created_at: datetime | None,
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
        matched_editors.update(_match_editor_markers(sw_raw, "EXIF"))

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


def _inspect_xmp_packet(raw_bytes: bytes, page: int) -> tuple[set[str], list[str]]:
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
            matched_editors.update(_match_editor_markers(val, "XMP"))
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
) -> list[FraudFinding]:
    """Inspect embedded image EXIF and XMP packets for editors and temporal paradoxes."""
    if not img.raw_bytes:
        return []

    exif_editors, exif_paradoxes = _inspect_exif_metadata(img.raw_bytes, pdf_created_at)
    xmp_editors, xmp_paradoxes = _inspect_xmp_packet(img.raw_bytes, img.page)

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


def _check_page_dpi_mismatch(
    page_num: int,
    substantial: list[EmbeddedImageInfo],
) -> FraudFinding | None:
    dpi_imgs = [im for im in substantial if im.effective_dpi is not None and im.effective_dpi > 0]
    if len(dpi_imgs) < 2:
        return None
    dpis = [float(im.effective_dpi or 0.0) for im in dpi_imgs]
    min_dpi = min(dpis)
    max_dpi = max(dpis)
    if min_dpi <= 0.0 or (max_dpi / min_dpi) < 1.8 or (max_dpi - min_dpi) < 40.0:
        return None

    lowest_img = min(dpi_imgs, key=lambda im: float(im.effective_dpi or 0.0))
    return FraudFinding(
        detector="pdf_xobjects",
        tier=1,
        code="XOBJECT_DPI_MISMATCH",
        severity="medium",
        signal_class="corroborating",
        signal_family="pdf_xobjects",
        confidence=0.74,
        title="Sibling image XObjects have conflicting effective DPI",
        detail=(
            f"Page {page_num} contains image XObjects with divergent effective DPI "
            f"({min_dpi:.1f} vs {max_dpi:.1f} DPI), consistent with a pasted raster patch."
        ),
        page=page_num,
        bbox=lowest_img.bbox,
        evidence_data={
            "kind": "xobject_dpi_mismatch",
            "min_dpi": min_dpi,
            "max_dpi": max_dpi,
            "ratio": round(max_dpi / min_dpi, 2),
            "images": [
                {
                    "name": im.name,
                    "width": im.width,
                    "height": im.height,
                    "effective_dpi": im.effective_dpi,
                    "bbox": list(im.bbox) if im.bbox else None,
                }
                for im in dpi_imgs
            ],
        },
    )


def _check_page_quant_mismatch(
    page_num: int,
    substantial: list[EmbeddedImageInfo],
) -> FraudFinding | None:
    q_sigs: list[tuple[EmbeddedImageInfo, tuple[tuple[int, tuple[int, ...]], ...]]] = []
    for im in substantial:
        q_tables = im.quantization_tables
        if q_tables is None and im.mime_type == "image/jpeg" and im.raw_bytes:
            q_tables = _extract_jpeg_quantization(im.raw_bytes)
        if q_tables:
            canonical_q = tuple(sorted((int(k), tuple(v)) for k, v in q_tables.items()))
            q_sigs.append((im, canonical_q))

    if len(q_sigs) < 2:
        return None
    unique_q = {sig for _, sig in q_sigs}
    if len(unique_q) < 2:
        return None

    target_img = q_sigs[-1][0]
    return FraudFinding(
        detector="pdf_xobjects",
        tier=1,
        code="XOBJECT_QUANT_MISMATCH",
        severity="high",
        signal_class="corroborating",
        signal_family="pdf_xobjects",
        confidence=0.80,
        title="Sibling JPEG XObjects use conflicting quantization tables",
        detail=(
            f"Page {page_num} contains {len(q_sigs)} JPEG XObjects encoded with "
            f"{len(unique_q)} distinct quantization tables, indicating spliced media."
        ),
        page=page_num,
        bbox=target_img.bbox,
        evidence_data={
            "kind": "xobject_quant_mismatch",
            "distinct_table_count": len(unique_q),
            "images": [
                {
                    "name": im.name,
                    "luma_dc": sig[0][1][0] if sig and sig[0][1] else None,
                    "table_hash": hashlib.sha256(repr(sig).encode("utf-8")).hexdigest()[:16],
                    "bbox": list(im.bbox) if im.bbox else None,
                }
                for im, sig in q_sigs
            ],
        },
    )


def _check_page_icc_mismatch(
    page_num: int,
    substantial: list[EmbeddedImageInfo],
) -> FraudFinding | None:
    icc_imgs = [im for im in substantial if im.icc_profile_hash]
    distinct_iccs = {im.icc_profile_hash for im in icc_imgs if im.icc_profile_hash}
    if len(distinct_iccs) < 2:
        return None

    return FraudFinding(
        detector="pdf_xobjects",
        tier=1,
        code="XOBJECT_ICC_MISMATCH",
        severity="medium",
        signal_class="corroborating",
        signal_family="pdf_xobjects",
        confidence=0.68,
        title="Sibling image XObjects embed conflicting ICC color profiles",
        detail=(
            f"Page {page_num} mixes {len(distinct_iccs)} distinct ICC color profiles "
            "across sibling embedded images."
        ),
        page=page_num,
        bbox=icc_imgs[-1].bbox,
        evidence_data={
            "kind": "xobject_icc_mismatch",
            "distinct_profile_count": len(distinct_iccs),
            "images": [
                {
                    "name": im.name,
                    "icc_profile_hash": im.icc_profile_hash[:16] if im.icc_profile_hash else None,
                    "bbox": list(im.bbox) if im.bbox else None,
                }
                for im in icc_imgs
            ],
        },
    )


def _check_page_sibling_mismatches(
    page_num: int,
    page_imgs: list[EmbeddedImageInfo],
) -> list[FraudFinding]:
    substantial = [im for im in page_imgs if im.width >= 24 and im.height >= 24]
    if len(substantial) < 2:
        return []
    checks = (
        _check_page_dpi_mismatch,
        _check_page_quant_mismatch,
        _check_page_icc_mismatch,
    )
    findings: list[FraudFinding] = []
    for check in checks:
        finding = check(page_num, substantial)
        if finding is not None:
            findings.append(finding)
    return findings


def analyze_pdf_xobjects(
    source: NormalizedDocument | bytes,
    *,
    max_pages: int = 10,
) -> list[FraudFinding]:
    """Audit embedded PDF image XObjects for DPI, JPEG Q-table, ICC, and EXIF/XMP anomalies."""
    if isinstance(source, NormalizedDocument):
        images = list(source.embedded_images)
        pdf_bytes: bytes | None = source.raw_bytes if source.is_pdf else None
    else:
        pdf_bytes = source
        images = _extract_xobjects_from_pdf(source, max_pages=max_pages)

    if not images:
        return []

    findings: list[FraudFinding] = []
    pdf_created_at = _extract_pdf_creation_date(pdf_bytes)

    by_page: dict[int, list[EmbeddedImageInfo]] = defaultdict(list)
    for img in images:
        if img.page <= max_pages:
            by_page[img.page].append(img)
        findings.extend(_inspect_image_exif_and_xmp(img, pdf_created_at=pdf_created_at))

    for page_num, page_imgs in sorted(by_page.items()):
        findings.extend(_check_page_sibling_mismatches(page_num, page_imgs))

    return findings
