"""Trustworthy PDFium visual forensics: opaque vector/image/annotation cover-ups over text.

Only deterministic cover-up contradictions are emitted:
- ``PDF_TEXT_COVERED``: an opaque filled vector path drawn *after* visible text covers it.
- ``PDF_IMAGE_OVER_TEXT``: an opaque raster image patch (< 60% page area) drawn *after* visible text
  covers it (transparent stamps/watermarks are excluded by checking the overlapping alpha channel).
- ``PDF_ANNOTATION_OVER_TEXT``: a drawing annotation (box, stamp, redact, free-text) covers visible
  text (highlights, underlines, links, and hidden annotations are ignored).

Noisy heuristics (unscaled ``Tf`` micro-font checks, white-fill text on banners, OCR invisible
layers) are deliberately excluded to keep false positives near zero on genuine documents.
"""

from __future__ import annotations

import ctypes
from contextlib import closing
from dataclasses import dataclass
from typing import Any

import pypdfium2 as pdfium
import pypdfium2.raw as raw
from PIL import ImageStat

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.document import PDFIUM_LOCK, BBox, norm_bbox, text_object_text

_MAX_OBJECTS_PER_PAGE = 5_000
_MIN_OPAQUE_ALPHA = 230
_MIN_COVERED_HEIGHT_RATIO = 0.60
_MIN_COVERED_WIDTH_PT = 10.0
_MIN_COVERED_WIDTH_RATIO = 0.25
_MAX_PATH_OVERLAY_PAGE_FRACTION = 0.85
_MAX_IMAGE_PATCH_PAGE_FRACTION = 0.60
_TEXT_RENDER_INVISIBLE = 3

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
    bounds: BBox
    text: str
    render_mode: int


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
    return not (page_area > 0 and (area / page_area) > _MAX_PATH_OVERLAY_PAGE_FRACTION)


def _image_patch_is_opaque(obj: Any, image_bounds: BBox, text_bounds: BBox) -> bool:
    """Confirm an overlapping image patch is opaque over the covered text (not a clear stamp)."""
    if not isinstance(obj, pdfium.PdfImage):
        return True
    try:
        with closing(obj.get_bitmap(render=True)) as bitmap:
            pil_img = bitmap.to_pil()
    except (pdfium.PdfiumError, ValueError, RuntimeError):
        return True
    with pil_img:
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
            for rec in texts:
                if rec.render_mode != _TEXT_RENDER_INVISIBLE and _overlaps_meaningfully(
                    rec.bounds, bounds
                ):
                    hits.append(
                        {
                            "page": page_number,
                            "covered_text": rec.text[:80],
                            "bbox": list(norm_bbox(rec.bounds, width, height)),
                        }
                    )
                    break
        finally:
            raw.FPDFPage_CloseAnnot(annot)
    return hits


def _record_path_cover(
    bounds: BBox,
    seen_texts: list[_TextRecord],
    covered_indices: set[int],
    *,
    page_number: int,
    width: float,
    height: float,
) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    for idx, rec in enumerate(seen_texts):
        if idx in covered_indices or rec.render_mode == _TEXT_RENDER_INVISIBLE:
            continue
        if _overlaps_meaningfully(rec.bounds, bounds):
            covered_indices.add(idx)
            hits.append(
                {
                    "page": page_number,
                    "covered_text": rec.text[:80],
                    "bbox": list(norm_bbox(rec.bounds, width, height)),
                }
            )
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
    hits: list[dict[str, Any]] = []
    for idx, rec in enumerate(seen_texts):
        if idx in image_covered_indices or rec.render_mode == _TEXT_RENDER_INVISIBLE:
            continue
        if _overlaps_meaningfully(rec.bounds, bounds) and _image_patch_is_opaque(
            obj, bounds, rec.bounds
        ):
            image_covered_indices.add(idx)
            hits.append(
                {
                    "page": page_number,
                    "covered_text": rec.text[:80],
                    "bbox": list(norm_bbox(rec.bounds, width, height)),
                }
            )
    return hits


def _inspect_page_objects(
    page: pdfium.PdfPage, page_number: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], bool]:
    """Return path-cover, image-cover, and annotation-cover hits, plus completion flag."""
    width, height = page.get_size()
    page_area = max(1.0, width * height)
    seen_texts: list[_TextRecord] = []
    covered_hits: list[dict[str, Any]] = []
    image_hits: list[dict[str, Any]] = []
    covered_indices: set[int] = set()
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
                if _has_alnum(text):
                    render_mode = int(raw.FPDFTextObj_GetTextRenderMode(obj))
                    seen_texts.append(
                        _TextRecord(bounds=bounds, text=text, render_mode=render_mode)
                    )
            elif obj_type == raw.FPDF_PAGEOBJ_PATH:
                if _is_opaque_filled_path(obj, bounds, page_area):
                    covered_hits.extend(
                        _record_path_cover(
                            bounds,
                            seen_texts,
                            covered_indices,
                            page_number=page_number,
                            width=width,
                            height=height,
                        )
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

    annotation_hits = _annotations_over_text(page, page_number, seen_texts)
    return covered_hits, image_hits, annotation_hits, complete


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
    capped_pages: list[int] = []
    try:
        with PDFIUM_LOCK, closing(pdfium.PdfDocument(data)) as doc:
            for index in range(min(len(doc), max_pages)):
                with closing(doc[index]) as page:
                    covered, images, annotated, complete = _inspect_page_objects(page, index + 1)
                    covered_all.extend(covered)
                    image_all.extend(images)
                    annotated_all.extend(annotated)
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
    return findings
