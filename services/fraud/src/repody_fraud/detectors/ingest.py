"""Stage 0 single-pass document normalization for pure forensic detectors.

Renders each page at most once, generates clean ``page_preview`` PNG artifacts,
and extracts PDF revisions, text blocks, embedded image XObjects, and font
inventories into an immutable ``NormalizedDocument`` shared across Tiers 1-3.
"""

from __future__ import annotations

import hashlib
import io
import math
import re
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pdfplumber
import pikepdf
import pypdfium2 as pdfium
import structlog
from PIL import Image

from repody_common.contracts import ArtifactRef
from repody_fraud.detectors.render import encode_png
from repody_fraud.schemas.analyses import GeneratedEvidence

log = structlog.get_logger(__name__)

_HARD_DECOMPRESSION_BOMB_PIXELS = 100_000_000
_DIRECT_LENGTH_RE = re.compile(rb"/Length\s+(\d+)(?!\s+\d+\s+R\b)")
_SUBSET_FONT_RE = re.compile(r"^([A-Z]{6})\+(.+)$")
_STREAM_PRECEDING_BYTES = frozenset(b" \t\r\n\f\x00>")


@dataclass(frozen=True, slots=True)
class PdfTextBlock:
    """Normalized text span extracted from a PDF page with font and render metadata."""

    text: str
    bbox: tuple[float, float, float, float]
    page: int
    font_name: str
    font_size: float
    render_mode: int | None = None


@dataclass(frozen=True, slots=True)
class EmbeddedImageInfo:
    """Metadata and raw bytes for an embedded PDF image XObject or standalone raster image."""

    page: int
    raw_bytes: bytes
    mime_type: str
    width: int
    height: int
    effective_dpi: float | None = None
    quantization_tables: dict[int, tuple[int, ...]] | None = None
    icc_profile_hash: str | None = None
    bbox: tuple[float, float, float, float] | None = None
    name: str | None = None


@dataclass(frozen=True, slots=True)
class FontUsage:
    """Per-page font inventory entry with subset and embedding status."""

    font_name: str
    subset_tag: str | None
    embedded: bool
    page: int
    char_count: int


@dataclass(frozen=True, slots=True)
class NormalizedDocument:
    """Immutable Stage 0 normalized representation of an uploaded document."""

    artifact: ArtifactRef
    raw_bytes: bytes
    mime_type: str
    is_pdf: bool
    sha256: str
    page_count: int
    dpi: int
    pages_rgb: list[np.ndarray] = field(default_factory=list)
    page_previews: list[GeneratedEvidence] = field(default_factory=list)
    pdf_revisions: list[bytes] = field(default_factory=list)
    pdf_text_blocks: list[PdfTextBlock] = field(default_factory=list)
    embedded_images: list[EmbeddedImageInfo] = field(default_factory=list)
    font_inventory: list[FontUsage] = field(default_factory=list)


def _clamp01(value: float) -> float:
    return round(min(1.0, max(0.0, value)), 4)


def _normalize_bbox(
    x0: float,
    top: float,
    x1: float,
    bottom: float,
    page_width: float,
    page_height: float,
) -> tuple[float, float, float, float]:
    if page_width <= 0.0 or page_height <= 0.0:
        return (0.0, 0.0, 0.0, 0.0)
    nx1 = _clamp01(x0 / page_width)
    ny1 = _clamp01(top / page_height)
    nx2 = _clamp01(x1 / page_width)
    ny2 = _clamp01(bottom / page_height)
    if nx2 < nx1:
        nx1, nx2 = nx2, nx1
    if ny2 < ny1:
        ny1, ny2 = ny2, ny1
    return (nx1, ny1, nx2, ny2)


def extract_pdf_revisions_safe(data: bytes) -> list[bytes]:
    """Slice raw PDF bytes at each non-stream ``%%EOF`` marker to recover revisions.

    Ignores ``%%EOF`` sequences embedded inside ``stream ... endstream`` payloads
    such as object streams, attachments, or compressed image data.
    """
    if not data.lstrip().startswith(b"%PDF-"):
        return []

    revisions: list[bytes] = []
    pos = 0
    total_len = len(data)

    while pos < total_len:
        next_eof = data.find(b"%%EOF", pos)
        if next_eof == -1:
            break

        next_stream = data.find(b"stream", pos)
        if next_stream != -1 and next_stream < next_eof:
            preceded_ok = next_stream == 0 or data[next_stream - 1] in _STREAM_PRECEDING_BYTES
            after_idx = next_stream + 6
            eol_len = 0
            if data[after_idx : after_idx + 2] == b"\r\n":
                eol_len = 2
            elif data[after_idx : after_idx + 1] == b"\n":
                eol_len = 1

            if preceded_ok and eol_len > 0:
                body_start = after_idx + eol_len
                jumped = False
                header_slice = data[max(0, next_stream - 256) : next_stream]
                length_matches = list(_DIRECT_LENGTH_RE.finditer(header_slice))
                if length_matches:
                    declared_len = int(length_matches[-1].group(1))
                    expected_end = body_start + declared_len
                    if declared_len >= 0 and expected_end <= total_len:
                        probe = data[expected_end : min(total_len, expected_end + 32)]
                        rel_end = probe.find(b"endstream")
                        if rel_end != -1:
                            pos = expected_end + rel_end + 9
                            jumped = True
                if not jumped:
                    end_pos = data.find(b"endstream", body_start)
                    pos = end_pos + 9 if end_pos != -1 else body_start
                continue

            pos = after_idx
            continue

        at_line_start = next_eof == 0 or data[next_eof - 1] in (10, 13)
        end = next_eof + 5
        if data[end : end + 2] == b"\r\n":
            end += 2
        elif data[end : end + 1] in (b"\n", b"\r"):
            end += 1

        if at_line_start and end > 32:
            revisions.append(data[:end])
        pos = end

    return revisions


def _extract_jpeg_quantization(img: Image.Image) -> dict[int, tuple[int, ...]] | None:
    raw_q = getattr(img, "quantization", None)
    if not isinstance(raw_q, dict) or not raw_q:
        return None
    tables: dict[int, tuple[int, ...]] = {}
    for table_id, values in raw_q.items():
        if isinstance(table_id, int):
            tables[table_id] = tuple(int(v) for v in values)
    return tables or None


def _extract_icc_hash(icc_bytes: bytes | None) -> str | None:
    if not icc_bytes:
        return None
    return hashlib.sha256(icc_bytes).hexdigest()


def _downscale_dimensions(width: int, height: int, max_pixels: int) -> tuple[int, int]:
    if width <= 0 or height <= 0 or width * height <= max_pixels:
        return width, height
    factor = math.sqrt(max_pixels / (width * height))
    new_w = max(1, math.floor(width * factor))
    new_h = max(1, math.floor(height * factor))
    return new_w, new_h


def _render_pdf_pages(
    data: bytes,
    *,
    max_pages: int,
    dpi: int,
    max_pixels_per_page: int,
) -> tuple[int, list[np.ndarray], list[GeneratedEvidence]]:
    doc = pdfium.PdfDocument(data)
    try:
        total_pages = len(doc)
        count = min(total_pages, max_pages)
        base_scale = dpi / 72.0
        pages_rgb: list[np.ndarray] = []
        previews: list[GeneratedEvidence] = []

        for idx in range(count):
            page = doc[idx]
            page_w_pt, page_h_pt = page.get_size()
            est_w = max(1.0, float(page_w_pt) * base_scale)
            est_h = max(1.0, float(page_h_pt) * base_scale)
            scale: Any = base_scale
            if est_w * est_h > max_pixels_per_page:
                scale = base_scale * math.sqrt(max_pixels_per_page / (est_w * est_h))

            bitmap = page.render(scale=scale)
            pil_img = bitmap.to_pil().convert("RGB")
            rgb = np.asarray(pil_img, dtype=np.uint8)
            pages_rgb.append(rgb)
            previews.append(
                GeneratedEvidence(
                    kind="page_preview",
                    mime_type="image/png",
                    data=encode_png(pil_img),
                    file_name=f"page-preview-p{idx + 1}.png",
                )
            )
        return total_pages, pages_rgb, previews
    finally:
        doc.close()


def _decode_raster_image(
    data: bytes,
    mime_type: str,
    *,
    max_pixels_per_page: int,
) -> tuple[list[np.ndarray], list[GeneratedEvidence], list[EmbeddedImageInfo]]:
    hard_limit = max(_HARD_DECOMPRESSION_BOMB_PIXELS, max_pixels_per_page)
    try:
        with Image.open(io.BytesIO(data)) as img:
            orig_w, orig_h = img.size
            if orig_w <= 0 or orig_h <= 0:
                raise ValueError("Image has invalid non-positive dimensions.")
            if orig_w * orig_h > hard_limit:
                raise ValueError(
                    f"Image pixel count ({orig_w * orig_h}) exceeds decompression-bomb limit ({hard_limit})."
                )

            quant_tables = _extract_jpeg_quantization(img)
            icc_raw = img.info.get("icc_profile")
            icc_hash = _extract_icc_hash(icc_raw if isinstance(icc_raw, bytes) else None)
            dpi_info = img.info.get("dpi")
            eff_dpi: float | None = None
            if (
                isinstance(dpi_info, tuple)
                and len(dpi_info) >= 2
                and float(dpi_info[0]) > 0
                and float(dpi_info[1]) > 0
            ):
                eff_dpi = round((float(dpi_info[0]) + float(dpi_info[1])) / 2.0, 2)

            resolved_mime = mime_type
            if not resolved_mime or resolved_mime == "application/octet-stream":
                fmt = (img.format or "").lower()
                if fmt in ("jpeg", "jpg"):
                    resolved_mime = "image/jpeg"
                elif fmt == "png":
                    resolved_mime = "image/png"
                elif fmt == "webp":
                    resolved_mime = "image/webp"

            embedded = EmbeddedImageInfo(
                page=1,
                raw_bytes=data,
                mime_type=resolved_mime,
                width=orig_w,
                height=orig_h,
                effective_dpi=eff_dpi,
                quantization_tables=quant_tables,
                icc_profile_hash=icc_hash,
                bbox=(0.0, 0.0, 1.0, 1.0),
                name=None,
            )

            if orig_w * orig_h > max_pixels_per_page:
                target_w, target_h = _downscale_dimensions(orig_w, orig_h, max_pixels_per_page)
                img.draft("RGB", (target_w, target_h))
                rgb_img = img.convert("RGB").resize((target_w, target_h), Image.Resampling.LANCZOS)
            else:
                rgb_img = img.convert("RGB")

            rgb = np.asarray(rgb_img, dtype=np.uint8)
            preview = GeneratedEvidence(
                kind="page_preview",
                mime_type="image/png",
                data=encode_png(rgb_img),
                file_name="page-preview-p1.png",
            )
            return [rgb], [preview], [embedded]
    except Image.DecompressionBombError as exc:
        raise ValueError("Image rejected by Pillow decompression-bomb guard.") from exc


def _font_has_embedded_stream(font_obj: Any) -> bool:
    if not isinstance(font_obj, pikepdf.Dictionary):
        return False
    descriptor = font_obj.get("/FontDescriptor")
    if isinstance(descriptor, pikepdf.Dictionary) and any(
        key in descriptor for key in ("/FontFile", "/FontFile2", "/FontFile3")
    ):
        return True
    descendants = font_obj.get("/DescendantFonts")
    if isinstance(descendants, pikepdf.Array):
        for desc in descendants:
            if _font_has_embedded_stream(desc):
                return True
    return False


def _collect_page_fonts_embedded(page: pikepdf.Page) -> dict[str, bool]:
    embedded_map: dict[str, bool] = {}
    resources = page.get("/Resources")
    if not isinstance(resources, pikepdf.Dictionary):
        return embedded_map
    fonts = resources.get("/Font")
    if not isinstance(fonts, pikepdf.Dictionary):
        return embedded_map
    for _key, font_obj in fonts.items():
        if not isinstance(font_obj, pikepdf.Dictionary):
            continue
        base_font = font_obj.get("/BaseFont")
        if base_font is None:
            continue
        name = str(base_font).lstrip("/")
        is_embedded = _font_has_embedded_stream(font_obj)
        embedded_map[name] = embedded_map.get(name, False) or is_embedded
    return embedded_map


def _extract_render_mode_hints(page: pikepdf.Page) -> tuple[int, dict[str, int]]:
    """Scan a page content stream for ``Tr`` text rendering mode directives.

    Returns ``(default_render_mode, text_snippet_to_mode)`` where ``text_snippet_to_mode``
    records any non-zero ``Tr`` mode keyed by emitted text snippet (and normalized tokens).
    """
    tr_stack: list[int] = [0]
    current_tr = 0
    seen_modes: set[int] = set()
    snippet_modes: dict[str, int] = {}

    try:
        instructions = pikepdf.parse_content_stream(page)
    except Exception:
        return 0, {}

    for operands, operator in instructions:
        op = str(operator)
        if op == "q":
            tr_stack.append(current_tr)
        elif op == "Q":
            if len(tr_stack) > 1:
                current_tr = tr_stack.pop()
        elif op == "Tr" and len(operands) >= 1:
            try:
                current_tr = int(operands[0])
            except (TypeError, ValueError):
                continue
        elif op in ("Tj", "'", '"') and operands:
            seen_modes.add(current_tr)
            if current_tr != 0:
                raw_str = operands[-1]
                text = str(raw_str).strip()
                if text:
                    snippet_modes[text] = current_tr
                    for token in text.split():
                        snippet_modes[token] = current_tr
        elif op == "TJ" and operands:
            seen_modes.add(current_tr)
            if current_tr != 0:
                parts: list[str] = []
                arr = operands[0]
                if isinstance(arr, pikepdf.Array):
                    for item in arr:
                        if isinstance(item, pikepdf.String):
                            parts.append(str(item))
                joined = "".join(parts).strip()
                if joined:
                    snippet_modes[joined] = current_tr
                    for token in joined.split():
                        snippet_modes[token] = current_tr

    if len(seen_modes) == 1:
        return next(iter(seen_modes)), snippet_modes
    return 0, snippet_modes


def _group_chars_into_blocks(
    chars: list[dict[str, Any]],
    *,
    page_num: int,
    page_width: float,
    page_height: float,
    default_render_mode: int,
    render_mode_hints: dict[str, int],
) -> list[PdfTextBlock]:
    if not chars:
        return []

    blocks: list[PdfTextBlock] = []
    cur_text: list[str] = []
    cur_font = ""
    cur_size = 0.0
    cur_x0 = 0.0
    cur_top = 0.0
    cur_x1 = 0.0
    cur_bottom = 0.0
    cur_mode: int | None = default_render_mode

    def flush() -> None:
        text = "".join(cur_text).strip()
        if not text:
            return
        resolved_mode = cur_mode
        if render_mode_hints:
            if text in render_mode_hints:
                resolved_mode = render_mode_hints[text]
            else:
                for token in text.split():
                    if token in render_mode_hints:
                        resolved_mode = render_mode_hints[token]
                        break
        blocks.append(
            PdfTextBlock(
                text=text,
                bbox=_normalize_bbox(cur_x0, cur_top, cur_x1, cur_bottom, page_width, page_height),
                page=page_num,
                font_name=cur_font,
                font_size=round(cur_size, 2),
                render_mode=resolved_mode,
            )
        )

    for ch in chars:
        glyph = str(ch.get("text", ""))
        if not glyph:
            continue
        font = str(ch.get("fontname") or "")
        size = float(ch.get("size") or 0.0)
        x0 = float(ch.get("x0") or 0.0)
        top = float(ch.get("top") or 0.0)
        x1 = float(ch.get("x1") or x0)
        bottom = float(ch.get("bottom") or top)

        if not cur_text:
            cur_text = [glyph]
            cur_font = font
            cur_size = size
            cur_x0, cur_top, cur_x1, cur_bottom = x0, top, x1, bottom
            cur_mode = default_render_mode
            continue

        same_font = font == cur_font and abs(size - cur_size) <= 0.25
        y_tol = max(2.0, cur_size * 0.45)
        same_line = abs(top - cur_top) <= y_tol
        x_gap = x0 - cur_x1
        close_x = -max(2.0, cur_size * 0.5) <= x_gap <= max(4.0, cur_size * 1.5)

        if same_font and same_line and close_x:
            if x_gap > max(1.5, cur_size * 0.25) and cur_text[-1] != " " and glyph != " ":
                cur_text.append(" ")
            cur_text.append(glyph)
            cur_x0 = min(cur_x0, x0)
            cur_top = min(cur_top, top)
            cur_x1 = max(cur_x1, x1)
            cur_bottom = max(cur_bottom, bottom)
        else:
            flush()
            cur_text = [glyph]
            cur_font = font
            cur_size = size
            cur_x0, cur_top, cur_x1, cur_bottom = x0, top, x1, bottom
            cur_mode = default_render_mode

    flush()
    return blocks


def _extract_pdf_image_xobjects(
    pike_page: pikepdf.Page,
    plumber_images: list[dict[str, Any]],
    *,
    page_num: int,
    page_width: float,
    page_height: float,
) -> list[EmbeddedImageInfo]:
    bbox_by_name: dict[str, tuple[tuple[float, float, float, float], float, float]] = {}
    for img_meta in plumber_images:
        raw_name = str(img_meta.get("name") or "").lstrip("/")
        if not raw_name:
            continue
        x0 = float(img_meta.get("x0") or 0.0)
        top = float(img_meta.get("top") or 0.0)
        x1 = float(img_meta.get("x1") or 0.0)
        bottom = float(img_meta.get("bottom") or 0.0)
        disp_w = abs(x1 - x0)
        disp_h = abs(bottom - top)
        bbox_by_name[raw_name] = (
            _normalize_bbox(x0, top, x1, bottom, page_width, page_height),
            disp_w,
            disp_h,
        )

    results: list[EmbeddedImageInfo] = []
    try:
        page_images = pike_page.get_images()
    except Exception:
        return results

    for key, raw_obj in page_images.items():
        clean_name = str(key).lstrip("/")
        if not isinstance(raw_obj, pikepdf.Stream):
            continue
        try:
            pdf_img = pikepdf.PdfImage(raw_obj)
            width = int(pdf_img.width)
            height = int(pdf_img.height)
            filters = [str(f) for f in pdf_img.filters]
        except Exception as exc:
            log.debug("pdf_xobject_header_skipped", page=page_num, name=clean_name, error=repr(exc))
            continue

        quant_tables: dict[int, tuple[int, ...]] | None = None
        icc_hash: str | None = None
        raw_bytes = b""
        mime_type = "application/octet-stream"

        icc_obj = getattr(pdf_img, "icc", None)
        if icc_obj is not None:
            try:
                to_bytes = getattr(icc_obj, "tobytes", None)
                if callable(to_bytes):
                    icc_raw_bytes = to_bytes()
                    if isinstance(icc_raw_bytes, bytes):
                        icc_hash = _extract_icc_hash(icc_raw_bytes)
            except Exception:
                icc_hash = None

        try:
            if filters == ["/DCTDecode"]:
                raw_bytes = bytes(raw_obj.read_raw_bytes())
                mime_type = "image/jpeg"
                with Image.open(io.BytesIO(raw_bytes)) as pil_jpeg:
                    quant_tables = _extract_jpeg_quantization(pil_jpeg)
                    if icc_hash is None:
                        icc_raw = pil_jpeg.info.get("icc_profile")
                        icc_hash = _extract_icc_hash(
                            icc_raw if isinstance(icc_raw, bytes) else None
                        )
            elif filters == ["/JPXDecode"]:
                raw_bytes = bytes(raw_obj.read_raw_bytes())
                mime_type = "image/jp2"
            else:
                pil_img = pdf_img.as_pil_image()
                raw_bytes = encode_png(pil_img)
                mime_type = "image/png"
                if icc_hash is None:
                    icc_raw = pil_img.info.get("icc_profile")
                    icc_hash = _extract_icc_hash(icc_raw if isinstance(icc_raw, bytes) else None)
        except Exception as exc:
            log.debug("pdf_xobject_decode_skipped", page=page_num, name=clean_name, error=repr(exc))
            continue

        placement = bbox_by_name.get(clean_name)
        bbox: tuple[float, float, float, float] | None = None
        eff_dpi: float | None = None
        if placement is not None:
            bbox, disp_w_pt, disp_h_pt = placement
            if disp_w_pt > 0.0 and disp_h_pt > 0.0:
                dpi_x = width / (disp_w_pt / 72.0)
                dpi_y = height / (disp_h_pt / 72.0)
                eff_dpi = round((dpi_x + dpi_y) / 2.0, 2)

        results.append(
            EmbeddedImageInfo(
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
        )

    return results


def _extract_pdf_structure_artifacts(
    data: bytes,
    *,
    max_pages: int,
) -> tuple[list[PdfTextBlock], list[EmbeddedImageInfo], list[FontUsage]]:
    text_blocks: list[PdfTextBlock] = []
    embedded_images: list[EmbeddedImageInfo] = []
    font_inventory: list[FontUsage] = []

    try:
        pike_pdf = pikepdf.open(io.BytesIO(data))
    except Exception:
        return text_blocks, embedded_images, font_inventory

    try:
        with pdfplumber.open(io.BytesIO(data)) as plumber_pdf:
            count = min(len(pike_pdf.pages), len(plumber_pdf.pages), max_pages)
            for idx in range(count):
                page_num = idx + 1
                pike_page = pike_pdf.pages[idx]
                plumber_page = plumber_pdf.pages[idx]
                page_w = float(plumber_page.width or 0.0)
                page_h = float(plumber_page.height or 0.0)

                embedded_map = _collect_page_fonts_embedded(pike_page)
                default_mode, mode_hints = _extract_render_mode_hints(pike_page)
                chars = list(plumber_page.chars or [])

                text_blocks.extend(
                    _group_chars_into_blocks(
                        chars,
                        page_num=page_num,
                        page_width=page_w,
                        page_height=page_h,
                        default_render_mode=default_mode,
                        render_mode_hints=mode_hints,
                    )
                )

                char_counts: dict[str, int] = {}
                for ch in chars:
                    fname = str(ch.get("fontname") or "")
                    if fname:
                        char_counts[fname] = char_counts.get(fname, 0) + 1

                all_fonts = set(char_counts.keys()) | set(embedded_map.keys())
                for fname in sorted(all_fonts):
                    match = _SUBSET_FONT_RE.match(fname)
                    subset_tag = match.group(1) if match else None
                    is_embedded = embedded_map.get(fname, False)
                    if not is_embedded and match is not None:
                        is_embedded = embedded_map.get(match.group(2), False)
                    font_inventory.append(
                        FontUsage(
                            font_name=fname,
                            subset_tag=subset_tag,
                            embedded=is_embedded,
                            page=page_num,
                            char_count=char_counts.get(fname, 0),
                        )
                    )

                embedded_images.extend(
                    _extract_pdf_image_xobjects(
                        pike_page,
                        list(plumber_page.images or []),
                        page_num=page_num,
                        page_width=page_w,
                        page_height=page_h,
                    )
                )
    except Exception:
        return text_blocks, embedded_images, font_inventory
    finally:
        pike_pdf.close()

    return text_blocks, embedded_images, font_inventory


def normalize_document(
    artifact: ArtifactRef,
    data: bytes,
    *,
    max_pages: int = 10,
    dpi: int = 150,
    max_pixels_per_page: int = 16_000_000,
) -> NormalizedDocument:
    """Run Stage 0 single-pass normalization on a PDF or raster document."""
    if not data:
        raise ValueError("Cannot normalize empty document bytes.")
    if max_pages < 1:
        raise ValueError("max_pages must be >= 1.")
    if dpi < 1:
        raise ValueError("dpi must be >= 1.")
    if max_pixels_per_page < 1:
        raise ValueError("max_pixels_per_page must be >= 1.")

    digest = hashlib.sha256(data).hexdigest()
    is_pdf = artifact.mime_type == "application/pdf" or data.lstrip().startswith(b"%PDF-")

    if is_pdf:
        revisions = extract_pdf_revisions_safe(data)
        total_pages, pages_rgb, page_previews = _render_pdf_pages(
            data,
            max_pages=max_pages,
            dpi=dpi,
            max_pixels_per_page=max_pixels_per_page,
        )
        text_blocks, embedded_images, font_inventory = _extract_pdf_structure_artifacts(
            data,
            max_pages=max_pages,
        )
        return NormalizedDocument(
            artifact=artifact,
            raw_bytes=data,
            mime_type="application/pdf",
            is_pdf=True,
            sha256=digest,
            page_count=total_pages,
            dpi=dpi,
            pages_rgb=pages_rgb,
            page_previews=page_previews,
            pdf_revisions=revisions,
            pdf_text_blocks=text_blocks,
            embedded_images=embedded_images,
            font_inventory=font_inventory,
        )

    pages_rgb, page_previews, embedded_images = _decode_raster_image(
        data,
        artifact.mime_type,
        max_pixels_per_page=max_pixels_per_page,
    )
    return NormalizedDocument(
        artifact=artifact,
        raw_bytes=data,
        mime_type=artifact.mime_type,
        is_pdf=False,
        sha256=digest,
        page_count=1,
        dpi=dpi,
        pages_rgb=pages_rgb,
        page_previews=page_previews,
        pdf_revisions=[],
        pdf_text_blocks=[],
        embedded_images=embedded_images,
        font_inventory=[],
    )
