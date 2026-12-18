"""Trustworthy PDFium visual forensics: opaque vector/image/annotation cover-ups over text.

Only deterministic cover-up contradictions are emitted:
- ``PDF_TEXT_COVERED``: an opaque simple filled vector shape drawn *after* visible text covers it
  (excluding hollow multi-subpath frames, clipped paths that leave text visible, and exact
  same-text layer redraws).
- ``PDF_IMAGE_OVER_TEXT``: an opaque raster image patch (< 60% page area) drawn *after* visible text
  covers it (transparent stamps/watermarks are excluded by checking the overlapping alpha channel).
- ``PDF_ANNOTATION_OVER_TEXT``: a drawing annotation (box, stamp, redact, free-text) covers visible
  text (highlights, underlines, links, and hidden annotations are ignored).

Per-glyph PDFs (Chrome, WeasyPrint, Cairo, LibreOffice) that emit one character per
``FPDF_PAGEOBJ_TEXT`` object are handled by grouping covered glyphs under each cover box and
requiring at least 2 combined alphanumeric characters.
"""

from __future__ import annotations

import ctypes
import unicodedata
from contextlib import closing
from dataclasses import dataclass
from typing import Any

import pypdfium2 as pdfium
import pypdfium2.raw as raw
from PIL import Image, ImageStat

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.document import PDFIUM_LOCK, BBox, norm_bbox, text_object_text

_MAX_OBJECTS_PER_PAGE = 5_000
_MIN_OPAQUE_ALPHA = 230
_MIN_COVERED_HEIGHT_RATIO = 0.60
_MIN_COVERED_WIDTH_PT = 10.0
_MIN_COVERED_WIDTH_RATIO = 0.25
_MAX_PATH_OVERLAY_PAGE_FRACTION = 0.85
_MAX_IMAGE_PATCH_PAGE_FRACTION = 0.60
_MAX_SIMPLE_COVER_SEGMENTS = 8
_CLIP_VERIFY_SCALE = 1.5
_CLIP_VISIBLE_TEXT_STDDEV = 12.0
_TEXT_RENDER_INVISIBLE = 3
_TEXT_RENDER_STROKE_ONLY = frozenset(
    {raw.FPDF_TEXTRENDERMODE_STROKE, raw.FPDF_TEXTRENDERMODE_STROKE_CLIP}
)
_MIN_VISIBLE_TEXT_ALPHA = 16
_NEAR_WHITE_CHANNEL = 245
_MIN_VISIBLE_FONT_PT = 1.5
_MIN_HIDDEN_PROMPT_WORDS = 6

# Drawing annotations that can hide printed text without modifying the content stream.
_DRAWING_ANNOTS = frozenset(
    {
        raw.FPDF_ANNOT_FREETEXT,
        raw.FPDF_ANNOT_SQUARE,
        raw.FPDF_ANNOT_CIRCLE,
        raw.FPDF_ANNOT_POLYGON,
        raw.FPDF_ANNOT_INK,
        raw.FPDF_ANNOT_STAMP,
        raw.FPDF_ANNOT_REDACT,
    }
)
_ANNOT_NOT_SHOWN = raw.FPDF_ANNOT_FLAG_HIDDEN | raw.FPDF_ANNOT_FLAG_NOVIEW


@dataclass(frozen=True, slots=True)
class _TextRecord:
    order: int
    bounds: BBox
    text: str
    render_mode: int


@dataclass(frozen=True, slots=True)
class _PathCover:
    order: int
    bounds: BBox
    has_clip: bool


def _read_fill_rgba(obj: Any) -> tuple[int, int, int, int] | None:
    r, g, b, a = ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint()
    ok = raw.FPDFPageObj_GetFillColor(
        obj, ctypes.byref(r), ctypes.byref(g), ctypes.byref(b), ctypes.byref(a)
    )
    if not ok:
        return None
    return (int(r.value), int(g.value), int(b.value), int(a.value))


def _has_alnum(text: str, *, minimum: int = 2) -> bool:
    count = 0
    for ch in text:
        if ch.isalnum():
            count += 1
            if count >= minimum:
                return True
    return False


def _norm_alnum(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", text).casefold() if ch.isalnum())


def _is_same_text_redraw(covered_text: str, later_texts: list[str]) -> bool:
    """True when text painted *after* the cover box reproduces the covered text verbatim.

    Numeric text requires exact equality so digit-prepend/suffix tampering (e.g. ``1200`` ->
    ``91200``) is never exempted. Pure-word headers/labels also allow containment when a full
    header redraws an earlier fragment (e.g. ``District of`` -> ``Western District of ...``).
    """
    norm_before = _norm_alnum(covered_text)
    if not norm_before:
        return False
    norm_after = _norm_alnum("".join(later_texts))
    if not norm_after:
        return False
    if norm_before == norm_after:
        return True
    has_digits = any(ch.isdigit() for ch in norm_before)
    return not has_digits and norm_before in norm_after


def _overlaps_meaningfully(text_bounds: BBox, cover_bounds: BBox) -> bool:
    t_left, t_bottom, t_right, t_top = text_bounds
    c_left, c_bottom, c_right, c_top = cover_bounds
    t_w = t_right - t_left
    t_h = t_top - t_bottom
    if t_w <= 0.5 or t_h <= 0.5:
        return False
    ov_w = min(t_right, c_right) - max(t_left, c_left)
    ov_h = min(t_top, c_top) - max(t_bottom, c_bottom)
    if ov_w <= 0 or ov_h <= 0:
        return False
    if ov_h / t_h < _MIN_COVERED_HEIGHT_RATIO:
        return False
    return ov_w >= _MIN_COVERED_WIDTH_PT or (ov_w / t_w) >= _MIN_COVERED_WIDTH_RATIO


def _is_simple_solid_path(obj: Any) -> bool:
    """Reject hollow multi-subpath frames/grids and complex curves whose bbox spans empty space."""
    nseg = int(raw.FPDFPath_CountSegments(obj))
    if nseg < 3 or nseg > _MAX_SIMPLE_COVER_SEGMENTS:
        return False
    moves = 0
    for idx in range(nseg):
        seg = raw.FPDFPath_GetPathSegment(obj, idx)
        if seg and int(raw.FPDFPathSegment_GetType(seg)) == raw.FPDF_SEGMENT_MOVETO:
            moves += 1
            if moves > 1:
                return False
    return moves == 1


def _path_has_clip(obj: Any) -> bool:
    clip = raw.FPDFPageObj_GetClipPath(obj)
    if not clip:
        return False
    return int(raw.FPDFClipPath_CountPaths(clip)) > 0


def _is_opaque_filled_path(obj: Any, bounds: BBox, page_area: float) -> bool:
    fillmode = ctypes.c_int()
    stroke = ctypes.c_int()
    if not raw.FPDFPath_GetDrawMode(obj, ctypes.byref(fillmode), ctypes.byref(stroke)):
        return False
    if fillmode.value == 0:
        return False
    rgba = _read_fill_rgba(obj)
    if rgba is None or rgba[3] < _MIN_OPAQUE_ALPHA:
        return False
    p_left, p_bottom, p_right, p_top = bounds
    area = max(0.0, p_right - p_left) * max(0.0, p_top - p_bottom)
    if page_area > 0 and (area / page_area) > _MAX_PATH_OVERLAY_PAGE_FRACTION:
        return False
    return _is_simple_solid_path(obj)


def _close_bitmap_if_owned(bitmap: pdfium.PdfBitmap) -> None:
    """Close only owned bitmaps; foreign bitmaps warn on explicit close and finalize safely."""
    if not getattr(bitmap, "warn_on_close", False):
        bitmap.close()


def _image_patch_is_opaque(obj: Any, image_bounds: BBox, text_bounds: BBox) -> bool:
    """Confirm an overlapping image patch is opaque over the covered text (not a clear stamp)."""
    if not isinstance(obj, pdfium.PdfImage):
        return True
    try:
        bitmap = obj.get_bitmap(render=True)
    except (pdfium.PdfiumError, ValueError, RuntimeError):
        return True
    try:
        pil_img = bitmap.to_pil()
        if "A" not in pil_img.getbands():
            return True
        i_left, i_bottom, i_right, i_top = image_bounds
        i_w = i_right - i_left
        i_h = i_top - i_bottom
        if i_w <= 0 or i_h <= 0 or pil_img.width <= 0 or pil_img.height <= 0:
            return True
        ov_left = max(i_left, text_bounds[0])
        ov_bottom = max(i_bottom, text_bounds[1])
        ov_right = min(i_right, text_bounds[2])
        ov_top = min(i_top, text_bounds[3])
        x0 = max(0, min(pil_img.width - 1, int(((ov_left - i_left) / i_w) * pil_img.width)))
        x1 = max(x0 + 1, min(pil_img.width, int(((ov_right - i_left) / i_w) * pil_img.width)))
        y0 = max(0, min(pil_img.height - 1, int(((i_top - ov_top) / i_h) * pil_img.height)))
        y1 = max(y0 + 1, min(pil_img.height, int(((i_top - ov_bottom) / i_h) * pil_img.height)))
        alpha_crop = pil_img.getchannel("A").crop((x0, y0, x1, y1))
        mean_alpha = float(ImageStat.Stat(alpha_crop).mean[0])
        return mean_alpha >= _MIN_OPAQUE_ALPHA
    except (pdfium.PdfiumError, ValueError, RuntimeError):
        return True
    finally:
        _close_bitmap_if_owned(bitmap)


def _merge_records(records: list[_TextRecord]) -> tuple[str, BBox]:
    """Join covered text objects in reading order (top-to-bottom, left-to-right) and union bounds."""
    ordered = sorted(records, key=lambda r: (-round(r.bounds[1] / 6.0), r.bounds[0]))
    combined = "".join(r.text for r in ordered)
    union: BBox = (
        min(r.bounds[0] for r in ordered),
        min(r.bounds[1] for r in ordered),
        max(r.bounds[2] for r in ordered),
        max(r.bounds[3] for r in ordered),
    )
    return combined, union


def _same_bounds(a: BBox, b: BBox, *, tol: float = 0.5) -> bool:
    return (
        abs(a[0] - b[0]) <= tol
        and abs(a[1] - b[1]) <= tol
        and abs(a[2] - b[2]) <= tol
        and abs(a[3] - b[3]) <= tol
    )


def _region_still_shows_text(
    rendered_gray: Image.Image,
    bounds: BBox,
    page_height: float,
    scale: float,
) -> bool:
    """True when the rendered pixels over ``bounds`` still contain high-contrast glyph strokes."""
    x0 = max(0, min(rendered_gray.width - 1, int(bounds[0] * scale)))
    x1 = max(x0 + 1, min(rendered_gray.width, int(bounds[2] * scale)))
    y0 = max(0, min(rendered_gray.height - 1, int((page_height - bounds[3]) * scale)))
    y1 = max(y0 + 1, min(rendered_gray.height, int((page_height - bounds[1]) * scale)))
    crop = rendered_gray.crop((x0, y0, x1, y1))
    stddev = float(ImageStat.Stat(crop).stddev[0])
    return stddev >= _CLIP_VISIBLE_TEXT_STDDEV


def _annotations_over_text(
    page: pdfium.PdfPage, page_number: int, texts: list[_TextRecord]
) -> list[dict[str, Any]]:
    """Drawing annotations whose rectangle covers visible text on the page."""
    width, height = page.get_size()
    hits: list[dict[str, Any]] = []
    for index in range(int(raw.FPDFPage_GetAnnotCount(page))):
        annot = raw.FPDFPage_GetAnnot(page, index)
        if not annot:
            continue
        try:
            subtype = int(raw.FPDFAnnot_GetSubtype(annot))
            if subtype not in _DRAWING_ANNOTS or raw.FPDFAnnot_GetFlags(annot) & _ANNOT_NOT_SHOWN:
                continue
            rect = raw.FS_RECTF()
            if not raw.FPDFAnnot_GetRect(annot, ctypes.byref(rect)):
                continue
            bounds: BBox = (
                min(rect.left, rect.right),
                min(rect.bottom, rect.top),
                max(rect.left, rect.right),
                max(rect.bottom, rect.top),
            )
            covered = [
                rec
                for rec in texts
                if rec.render_mode != _TEXT_RENDER_INVISIBLE
                and _overlaps_meaningfully(rec.bounds, bounds)
            ]
            if not covered:
                continue
            combined, union = _merge_records(covered)
            if _has_alnum(combined, minimum=2):
                hits.append(
                    {
                        "page": page_number,
                        "covered_text": combined[:80],
                        "bbox": list(norm_bbox(union, width, height)),
                    }
                )
        finally:
            raw.FPDFPage_CloseAnnot(annot)
    return hits


def _evaluate_path_covers(
    page: pdfium.PdfPage,
    path_covers: list[_PathCover],
    seen_texts: list[_TextRecord],
    dedup_texts: list[tuple[int, BBox]],
    *,
    page_number: int,
    width: float,
    height: float,
) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    covered_indices: set[int] = set()
    rendered_gray: Image.Image | None = None
    try:
        for cover in path_covers:
            matched_indices: list[int] = []
            matched_records: list[_TextRecord] = []
            for idx, rec in enumerate(seen_texts):
                if rec.order >= cover.order:
                    break
                if idx in covered_indices or rec.render_mode == _TEXT_RENDER_INVISIBLE:
                    continue
                if _overlaps_meaningfully(rec.bounds, cover.bounds):
                    matched_indices.append(idx)
                    matched_records.append(rec)
            if not matched_records:
                continue
            combined, union = _merge_records(matched_records)
            if not _has_alnum(combined, minimum=2):
                continue
            later = [
                rec
                for rec in seen_texts
                if rec.order > cover.order
                and rec.render_mode != _TEXT_RENDER_INVISIBLE
                and _overlaps_meaningfully(rec.bounds, cover.bounds)
            ]
            if later:
                later_text, _ = _merge_records(later)
                if _is_same_text_redraw(combined, [later_text]):
                    continue
            elif all(
                any(
                    d_order > cover.order and _same_bounds(rec.bounds, d_bounds)
                    for d_order, d_bounds in dedup_texts
                )
                for rec in matched_records
            ):
                # PDFium deduplicates identical text redrawn at the exact same coordinates
                # (returning "" from FPDFTextObj_GetText for the duplicate object).
                continue
            elif cover.has_clip:
                if rendered_gray is None:
                    with closing(page.render(scale=_CLIP_VERIFY_SCALE)) as bmp:  # pyright: ignore[reportArgumentType]
                        gray: Image.Image = bmp.to_pil().convert("L")
                        rendered_gray = gray
                if rendered_gray is not None and _region_still_shows_text(
                    rendered_gray, union, height, _CLIP_VERIFY_SCALE
                ):
                    continue
            covered_indices.update(matched_indices)
            hits.append(
                {
                    "page": page_number,
                    "covered_text": combined[:80],
                    "bbox": list(norm_bbox(union, width, height)),
                }
            )
    finally:
        if rendered_gray is not None:
            rendered_gray.close()
    return hits


def _record_image_cover(
    obj: Any,
    bounds: BBox,
    seen_texts: list[_TextRecord],
    image_covered_indices: set[int],
    *,
    page_number: int,
    width: float,
    height: float,
) -> list[dict[str, Any]]:
    matched_indices: list[int] = []
    matched_records: list[_TextRecord] = []
    for idx, rec in enumerate(seen_texts):
        if idx in image_covered_indices or rec.render_mode == _TEXT_RENDER_INVISIBLE:
            continue
        if _overlaps_meaningfully(rec.bounds, bounds) and _image_patch_is_opaque(
            obj, bounds, rec.bounds
        ):
            matched_indices.append(idx)
            matched_records.append(rec)
    if not matched_records:
        return []
    combined, union = _merge_records(matched_records)
    if not _has_alnum(combined, minimum=2):
        return []
    image_covered_indices.update(matched_indices)
    return [
        {
            "page": page_number,
            "covered_text": combined[:80],
            "bbox": list(norm_bbox(union, width, height)),
        }
    ]


def _read_font_size(obj: Any) -> float | None:
    size = ctypes.c_float()
    return float(size.value) if raw.FPDFTextObj_GetFontSize(obj, ctypes.byref(size)) else None


def _hidden_text_reason(
    obj: Any, render_mode: int, bounds: BBox, width: float, height: float
) -> str | None:
    """Return a hidden-text category if ``obj`` is micro-font, off-page, transparent, or near-white."""
    if render_mode == _TEXT_RENDER_INVISIBLE:
        return None
    font_size = _read_font_size(obj)
    left, bottom, right, top = bounds
    if (
        font_size is not None
        and font_size < _MIN_VISIBLE_FONT_PT
        and (top - bottom) < _MIN_VISIBLE_FONT_PT
    ):
        return "micro_font"
    if right <= 0.0 or left >= width or top <= 0.0 or bottom >= height:
        return "off_page"
    if render_mode in _TEXT_RENDER_STROKE_ONLY or (rgba := _read_fill_rgba(obj)) is None:
        return None
    r, g, b, a = rgba
    if a < _MIN_VISIBLE_TEXT_ALPHA:
        return "transparent_text"
    if r >= _NEAR_WHITE_CHANNEL and g >= _NEAR_WHITE_CHANNEL and b >= _NEAR_WHITE_CHANNEL:
        return "white_on_white"
    return None


def _evaluate_hidden_text(
    page: pdfium.PdfPage,
    candidates: list[tuple[_TextRecord, str]],
    *,
    has_visible_text: bool,
    page_number: int,
    width: float,
    height: float,
) -> list[dict[str, Any]]:
    """Confirm white-on-white candidates against rendered pixels; report hidden text hits.

    Requires visible text elsewhere on the page plus hidden digits or a multi-word sentence so
    benign white decorative titles or empty-template placeholders never false-positive.
    """
    if not candidates or not has_visible_text:
        return []
    confirmed: list[tuple[_TextRecord, str]] = []
    rendered_gray: Image.Image | None = None
    try:
        for rec, reason in candidates:
            if reason == "white_on_white":
                if rendered_gray is None:
                    with closing(page.render(scale=_CLIP_VERIFY_SCALE)) as bmp:  # pyright: ignore[reportArgumentType]
                        gray: Image.Image = bmp.to_pil().convert("L")
                        rendered_gray = gray
                if rendered_gray is not None and _region_still_shows_text(
                    rendered_gray, rec.bounds, height, _CLIP_VERIFY_SCALE
                ):
                    continue
            confirmed.append((rec, reason))
    finally:
        if rendered_gray is not None:
            rendered_gray.close()
    if not confirmed:
        return []
    records = [rec for rec, _ in confirmed]
    combined, union = _merge_records(records)
    if not _has_alnum(combined, minimum=2):
        return []
    has_digits = any(ch.isdigit() for ch in combined)
    if not has_digits and len(combined.split()) < _MIN_HIDDEN_PROMPT_WORDS:
        return []
    reasons = sorted({reason for _, reason in confirmed})
    return [
        {
            "page": page_number,
            "hidden_text": combined[:80],
            "reasons": reasons,
            "bbox": list(norm_bbox(union, width, height)),
        }
    ]


def _inspect_page_objects(
    page: pdfium.PdfPage, page_number: int
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    bool,
]:
    """Return path-cover, image-cover, annotation-cover, and hidden-text hits, plus completion."""
    width, height = page.get_size()
    page_area = max(1.0, width * height)
    seen_texts: list[_TextRecord] = []
    hidden_candidates: list[tuple[_TextRecord, str]] = []
    dedup_texts: list[tuple[int, BBox]] = []
    path_covers: list[_PathCover] = []
    image_hits: list[dict[str, Any]] = []
    image_covered_indices: set[int] = set()
    complete = True

    with closing(page.get_textpage()) as textpage:
        for count, obj in enumerate(page.get_objects(max_depth=4)):
            if count >= _MAX_OBJECTS_PER_PAGE:
                complete = False
                break
            try:
                bounds = obj.get_bounds()
            except pdfium.PdfiumError:
                continue
            obj_type = int(raw.FPDFPageObj_GetType(obj))
            if obj_type == raw.FPDF_PAGEOBJ_TEXT:
                text = text_object_text(obj, textpage)
                render_mode = int(raw.FPDFTextObj_GetTextRenderMode(obj))
                if _has_alnum(text, minimum=1):
                    rec = _TextRecord(
                        order=count, bounds=bounds, text=text, render_mode=render_mode
                    )
                    seen_texts.append(rec)
                    if reason := _hidden_text_reason(obj, render_mode, bounds, width, height):
                        hidden_candidates.append((rec, reason))
                elif not text and render_mode != _TEXT_RENDER_INVISIBLE:
                    dedup_texts.append((count, bounds))
            elif obj_type == raw.FPDF_PAGEOBJ_PATH:
                if _is_opaque_filled_path(obj, bounds, page_area):
                    path_covers.append(
                        _PathCover(order=count, bounds=bounds, has_clip=_path_has_clip(obj))
                    )
            elif obj_type == raw.FPDF_PAGEOBJ_IMAGE:
                i_left, i_bottom, i_right, i_top = bounds
                area_fraction = (
                    max(0.0, i_right - i_left) * max(0.0, i_top - i_bottom)
                ) / page_area
                if seen_texts and area_fraction < _MAX_IMAGE_PATCH_PAGE_FRACTION:
                    image_hits.extend(
                        _record_image_cover(
                            obj,
                            bounds,
                            seen_texts,
                            image_covered_indices,
                            page_number=page_number,
                            width=width,
                            height=height,
                        )
                    )

    covered_hits = _evaluate_path_covers(
        page,
        path_covers,
        seen_texts,
        dedup_texts,
        page_number=page_number,
        width=width,
        height=height,
    )
    annotation_hits = _annotations_over_text(page, page_number, seen_texts)
    hidden_orders = {rec.order for rec, _ in hidden_candidates}
    has_visible_text = any(
        rec.render_mode != _TEXT_RENDER_INVISIBLE and rec.order not in hidden_orders
        for rec in seen_texts
    )
    hidden_hits = _evaluate_hidden_text(
        page,
        hidden_candidates,
        has_visible_text=has_visible_text,
        page_number=page_number,
        width=width,
        height=height,
    )
    return covered_hits, image_hits, annotation_hits, hidden_hits, complete


def _not_fully_inspected(detail: str, pages: list[int]) -> FraudFinding:
    return FraudFinding(
        detector="pdf_visual",
        code="INCOMPLETE_PAGE_COVERAGE",
        severity="low",
        signal_class="contextual",
        signal_family="scan_coverage",
        title="Not fully inspected",
        detail=detail,
        page=pages[0] if pages else None,
        evidence_data={"pages": pages[:20]},
    )


def analyze_pdf_visual(data: bytes, *, max_pages: int) -> list[FraudFinding]:
    """Detect Z-order opaque vector whiteouts, image patches, and drawing annotations over text."""
    if not data.lstrip().startswith(b"%PDF-"):
        return []
    covered_all: list[dict[str, Any]] = []
    image_all: list[dict[str, Any]] = []
    annotated_all: list[dict[str, Any]] = []
    hidden_all: list[dict[str, Any]] = []
    capped_pages: list[int] = []
    try:
        with PDFIUM_LOCK, closing(pdfium.PdfDocument(data)) as doc:
            for index in range(min(len(doc), max_pages)):
                with closing(doc[index]) as page:
                    covered, images, annotated, hidden, complete = _inspect_page_objects(
                        page, index + 1
                    )
                    covered_all.extend(covered)
                    image_all.extend(images)
                    annotated_all.extend(annotated)
                    hidden_all.extend(hidden)
                    if not complete:
                        capped_pages.append(index + 1)
    except (pdfium.PdfiumError, ValueError, RuntimeError) as exc:
        return [_not_fully_inspected(f"The visual check could not read the PDF: {exc}", [])]

    findings: list[FraudFinding] = []
    if capped_pages:
        findings.append(
            _not_fully_inspected(
                f"Page {capped_pages[0]} has more than {_MAX_OBJECTS_PER_PAGE:,} drawing objects; "
                "the visual check stopped there.",
                capped_pages,
            )
        )
    if covered_all:
        first = covered_all[0]
        findings.append(
            FraudFinding(
                detector="pdf_visual",
                code="PDF_TEXT_COVERED",
                severity="high",
                signal_class="hard",
                signal_family="pdf_visual",
                confidence=0.92,
                title="Opaque shape covers earlier text",
                detail=(
                    f"Page {first['page']}: an opaque filled shape drawn after text covers "
                    f"{first['covered_text']!r} ({len(covered_all)} covered element(s))."
                ),
                page=first["page"],
                bbox=tuple(first["bbox"]),
                evidence_data={
                    "kind": "covered_text",
                    "covered_count": len(covered_all),
                    "examples": covered_all[:10],
                },
            )
        )
    if image_all:
        first = image_all[0]
        findings.append(
            FraudFinding(
                detector="pdf_visual",
                code="PDF_IMAGE_OVER_TEXT",
                severity="high",
                signal_class="hard",
                signal_family="pdf_visual",
                confidence=0.92,
                title="Opaque image patch covers earlier text",
                detail=(
                    f"Page {first['page']}: an opaque image drawn after text covers "
                    f"{first['covered_text']!r} ({len(image_all)} covered element(s))."
                ),
                page=first["page"],
                bbox=tuple(first["bbox"]),
                evidence_data={
                    "kind": "image_over_text",
                    "covered_count": len(image_all),
                    "examples": image_all[:10],
                },
            )
        )
    if annotated_all:
        first = annotated_all[0]
        findings.append(
            FraudFinding(
                detector="pdf_visual",
                code="PDF_ANNOTATION_OVER_TEXT",
                severity="medium",
                signal_class="corroborating",
                signal_family="pdf_visual",
                confidence=0.8,
                title="Annotation drawn over text",
                detail=(
                    f"Page {first['page']}: an annotation (box, stamp, drawing or added text) "
                    f"is drawn over {first['covered_text']!r} ({len(annotated_all)} element(s))."
                ),
                page=first["page"],
                bbox=tuple(first["bbox"]),
                evidence_data={
                    "kind": "annotation_over_text",
                    "covered_count": len(annotated_all),
                    "examples": annotated_all[:10],
                },
            )
        )
    if hidden_all:
        first = hidden_all[0]
        findings.append(
            FraudFinding(
                detector="pdf_visual",
                code="PDF_HIDDEN_TEXT",
                severity="high",
                signal_class="hard",
                signal_family="pdf_visual",
                confidence=0.92,
                title="Hidden text embedded on page",
                detail=(
                    f"Page {first['page']}: visually hidden text ({', '.join(first['reasons'])}) "
                    f"contains {first['hidden_text']!r} ({len(hidden_all)} page(s))."
                ),
                page=first["page"],
                bbox=tuple(first["bbox"]),
                evidence_data={
                    "kind": "hidden_text",
                    "hidden_count": len(hidden_all),
                    "examples": hidden_all[:10],
                },
            )
        )
    return findings
