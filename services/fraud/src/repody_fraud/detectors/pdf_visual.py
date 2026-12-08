"""Zero-ML PDFium visual forensics: whiteout over text (drawn or as an annotation), hidden text."""

from __future__ import annotations

import ctypes
from contextlib import closing
from dataclasses import dataclass
from typing import Any

import pypdfium2 as pdfium
import pypdfium2.raw as raw

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.document import PDFIUM_LOCK

_MAX_OBJECTS_PER_PAGE = 5_000
_MIN_OPAQUE_ALPHA = 230
_MIN_COVERED_HEIGHT_RATIO = 0.60
_MIN_COVERED_WIDTH_PT = 10.0
_MIN_COVERED_WIDTH_RATIO = 0.25
_MAX_OVERLAY_PAGE_FRACTION = 0.85
_MICRO_FONT_PT = 1.5
_WHITE_RGB_THRESHOLD = 250
_TEXT_RENDER_INVISIBLE = 3
_TEXT_RENDER_FILL_MODES = frozenset({0, 2, 4, 6})
# Annotations that draw a shape or text on the page (not links, form fields, notes or highlights):
# drawn over the page's text, one can hide an amount without touching the content stream.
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
    bounds: tuple[float, float, float, float]
    text: str
    font_size: float
    render_mode: int
    fill_rgba: tuple[int, int, int, int] | None


def _clamp(value: float, limit: float) -> float:
    return round(min(1.0, max(0.0, value / limit)), 4) if limit > 0 else 0.0


def _norm_bbox(
    bounds: tuple[float, float, float, float], width: float, height: float
) -> tuple[float, float, float, float]:
    left, bottom, right, top = bounds
    return (
        _clamp(left, width),
        _clamp(height - top, height),
        _clamp(right, width),
        _clamp(height - bottom, height),
    )


def _read_fill_rgba(obj: Any) -> tuple[int, int, int, int] | None:
    r, g, b, a = ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint()
    ok = raw.FPDFPageObj_GetFillColor(
        obj, ctypes.byref(r), ctypes.byref(g), ctypes.byref(b), ctypes.byref(a)
    )
    if not ok:
        return None
    return (int(r.value), int(g.value), int(b.value), int(a.value))


def _read_text(obj: Any, textpage: pdfium.PdfTextPage) -> str:
    nbytes = int(raw.FPDFTextObj_GetText(obj, textpage, None, 0))
    if nbytes <= 2:
        return ""
    buf = ctypes.create_string_buffer(nbytes)
    raw.FPDFTextObj_GetText(
        obj, textpage, ctypes.cast(buf, ctypes.POINTER(ctypes.c_ushort)), nbytes
    )
    return buf.raw[: nbytes - 2].decode("utf-16-le", errors="replace").strip()


def _has_alnum(text: str, *, minimum: int = 2) -> bool:
    count = 0
    for ch in text:
        if ch.isalnum():
            count += 1
            if count >= minimum:
                return True
    return False


def _overlaps_meaningfully(
    text_bounds: tuple[float, float, float, float],
    path_bounds: tuple[float, float, float, float],
) -> bool:
    t_left, t_bottom, t_right, t_top = text_bounds
    p_left, p_bottom, p_right, p_top = path_bounds
    t_w = t_right - t_left
    t_h = t_top - t_bottom
    if t_w <= 0.5 or t_h <= 0.5:
        return False
    ov_w = min(t_right, p_right) - max(t_left, p_left)
    ov_h = min(t_top, p_top) - max(t_bottom, p_bottom)
    if ov_w <= 0 or ov_h <= 0:
        return False
    if ov_h / t_h < _MIN_COVERED_HEIGHT_RATIO:
        return False
    return ov_w >= _MIN_COVERED_WIDTH_PT or (ov_w / t_w) >= _MIN_COVERED_WIDTH_RATIO


def _is_opaque_filled_path(
    obj: Any, bounds: tuple[float, float, float, float], page_area: float
) -> bool:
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
    return not (page_area > 0 and (area / page_area) > _MAX_OVERLAY_PAGE_FRACTION)


def _annotations_over_text(
    page: pdfium.PdfPage, page_number: int, texts: list[_TextRecord]
) -> list[dict[str, Any]]:
    """Drawing annotations whose rectangle covers text of the page."""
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
            bounds = (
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
                            "bbox": list(_norm_bbox(rec.bounds, width, height)),
                        }
                    )
                    break
        finally:
            raw.FPDFPage_CloseAnnot(annot)
    return hits


def _inspect_page_objects(
    page: pdfium.PdfPage, page_number: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], bool]:
    """Covered-text, hidden-text and annotation-over-text hits, and whether every object was read."""
    width, height = page.get_size()
    page_area = max(1.0, width * height)
    seen_texts: list[_TextRecord] = []
    dark_backgrounds: list[tuple[float, float, float, float]] = []
    covered_hits: list[dict[str, Any]] = []
    covered_indices: set[int] = set()
    has_full_page_image = False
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
            if obj_type == raw.FPDF_PAGEOBJ_IMAGE:
                i_left, i_bottom, i_right, i_top = bounds
                if (max(0.0, i_right - i_left) * max(0.0, i_top - i_bottom)) / page_area >= 0.60:
                    has_full_page_image = True
                dark_backgrounds.append(bounds)
                continue

            if obj_type == raw.FPDF_PAGEOBJ_TEXT:
                text = _read_text(obj, textpage)
                if not _has_alnum(text):
                    continue
                font_size = ctypes.c_float()
                raw.FPDFTextObj_GetFontSize(obj, ctypes.byref(font_size))
                render_mode = int(raw.FPDFTextObj_GetTextRenderMode(obj))
                seen_texts.append(
                    _TextRecord(
                        bounds=bounds,
                        text=text,
                        font_size=float(font_size.value),
                        render_mode=render_mode,
                        fill_rgba=_read_fill_rgba(obj),
                    )
                )
                continue

            if obj_type == raw.FPDF_PAGEOBJ_PATH:
                rgba = _read_fill_rgba(obj)
                if (
                    rgba is not None
                    and rgba[3] >= _MIN_OPAQUE_ALPHA
                    and min(rgba[0], rgba[1], rgba[2]) < _WHITE_RGB_THRESHOLD
                ):
                    dark_backgrounds.append(bounds)
                if _is_opaque_filled_path(obj, bounds, page_area):
                    for idx, rec in enumerate(seen_texts):
                        if idx in covered_indices or rec.render_mode == _TEXT_RENDER_INVISIBLE:
                            continue
                        if _overlaps_meaningfully(rec.bounds, bounds):
                            covered_indices.add(idx)
                            covered_hits.append(
                                {
                                    "page": page_number,
                                    "covered_text": rec.text[:80],
                                    "bbox": list(_norm_bbox(rec.bounds, width, height)),
                                }
                            )

    hidden_hits: list[dict[str, Any]] = []
    for rec in seen_texts:
        reason: str | None = None
        if rec.render_mode == _TEXT_RENDER_INVISIBLE and not has_full_page_image:
            reason = "invisible_render_mode"
        elif 0.0 < rec.font_size < _MICRO_FONT_PT:
            reason = "micro_font"
        elif (
            rec.render_mode in _TEXT_RENDER_FILL_MODES
            and rec.fill_rgba is not None
            and rec.fill_rgba[3] >= _MIN_OPAQUE_ALPHA
            and rec.fill_rgba[0] >= _WHITE_RGB_THRESHOLD
            and rec.fill_rgba[1] >= _WHITE_RGB_THRESHOLD
            and rec.fill_rgba[2] >= _WHITE_RGB_THRESHOLD
            and not any(_overlaps_meaningfully(rec.bounds, bg) for bg in dark_backgrounds)
        ):
            reason = "white_fill_text"
        if reason is not None:
            hidden_hits.append(
                {
                    "page": page_number,
                    "reason": reason,
                    "text": rec.text[:80],
                    "font_size": round(rec.font_size, 2),
                    "bbox": list(_norm_bbox(rec.bounds, width, height)),
                }
            )
    annotation_hits = _annotations_over_text(page, page_number, seen_texts)
    return covered_hits, hidden_hits, annotation_hits, complete


def _not_fully_inspected(detail: str, pages: list[int]) -> FraudFinding:
    # Same code as scoring.INCOMPLETE_COVERAGE (detectors don't import the app layer): sends the
    # document to review instead of letting padding or a parse error pass it unchecked.
    return FraudFinding(
        detector="pdf_visual",
        tier=1,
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
    """Detect Z-order opaque whiteout over text and suspicious hidden text via PDFium."""
    if not data.lstrip().startswith(b"%PDF-"):
        return []
    covered_all: list[dict[str, Any]] = []
    hidden_all: list[dict[str, Any]] = []
    annotated_all: list[dict[str, Any]] = []
    capped_pages: list[int] = []
    try:
        with PDFIUM_LOCK, closing(pdfium.PdfDocument(data)) as doc:
            for index in range(min(len(doc), max_pages)):
                with closing(doc[index]) as page:
                    covered, hidden, annotated, complete = _inspect_page_objects(page, index + 1)
                    covered_all.extend(covered)
                    hidden_all.extend(hidden)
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
                tier=1,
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
    if annotated_all:
        first = annotated_all[0]
        findings.append(
            FraudFinding(
                detector="pdf_visual",
                tier=1,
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
                tier=1,
                code="PDF_HIDDEN_TEXT",
                severity="medium",
                signal_class="corroborating",
                signal_family="pdf_visual",
                confidence=0.75,
                title="Hidden or microscopic text present in PDF",
                detail=(
                    f"Page {first['page']}: found {len(hidden_all)} hidden text element(s) "
                    f"({first['reason']})."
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
