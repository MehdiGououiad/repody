"""Text added by a second program: one font embedded as two subsets on the same page.

A PDF writer embeds the glyphs a document uses as a font subset, named with a six-letter tag
before the PostScript name (ISO 32000-2, 9.6.4: ``ABCDEF+Arial``). A program that later adds or
replaces text on the page embeds its own subset of the same font, under another tag. PDFium reads
the font each text object is drawn with (``FPDFTextObj_GetFont``, ``FPDFFont_GetBaseFontName``).

Some genuine writers also embed a font twice (once per encoding), so this is context for the
reviewer, with the text the less-used subset draws: it does not send a document to review alone.
"""

from __future__ import annotations

import ctypes
import re
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from typing import Any

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.document import PDFIUM_LOCK, BBox, norm_bbox, text_object_text

PDF_FONT_SUBSETS_MIXED = "PDF_FONT_SUBSETS_MIXED"
_SUBSET_TAG = re.compile(r"[A-Z]{6}\+")
_MAX_OBJECTS_PER_PAGE = 5_000
_MAX_EXAMPLES = 10


@dataclass(frozen=True, slots=True)
class _Drawn:
    order: int  # the text object's place in the page's drawing order
    text: str
    bbox: BBox


@dataclass(frozen=True, slots=True)
class _MixedFont:
    page: int
    font: str
    subsets: dict[str, int]  # subset tag -> text objects drawn with it
    added: list[_Drawn]  # the text drawn with the less-used subset


def _base_font_name(font: Any) -> str:
    size = int(pdfium_c.FPDFFont_GetBaseFontName(font, None, 0))
    if size <= 1:
        return ""
    buffer = ctypes.create_string_buffer(size)
    pdfium_c.FPDFFont_GetBaseFontName(font, buffer, size)
    return buffer.value.decode("utf-8", errors="replace")


def _mixed_fonts(page: pdfium.PdfPage, page_number: int) -> list[_MixedFont]:
    width, height = page.get_size()
    drawn: defaultdict[str, defaultdict[str, list[_Drawn]]] = defaultdict(lambda: defaultdict(list))
    with closing(page.get_textpage()) as textpage:
        for order, obj in enumerate(page.get_objects(max_depth=4)):
            if order >= _MAX_OBJECTS_PER_PAGE:  # the visual check reports the page as capped
                break
            if int(pdfium_c.FPDFPageObj_GetType(obj)) != pdfium_c.FPDF_PAGEOBJ_TEXT:
                continue
            font = pdfium_c.FPDFTextObj_GetFont(obj)
            base_font = _base_font_name(font) if font else ""
            tag = _SUBSET_TAG.match(base_font)
            if tag is None:  # not a subset: nothing to compare
                continue
            name = base_font[tag.end() :]
            try:
                bounds = obj.get_bounds()
            except pdfium.PdfiumError:
                continue
            text = text_object_text(obj, textpage)
            drawn[name][tag.group()[:-1]].append(
                _Drawn(order, text[:80], norm_bbox(bounds, width, height))
            )
    mixed: list[_MixedFont] = []
    for name, by_tag in drawn.items():
        if len(by_tag) < 2:
            continue
        # The less-used subset; on a tie, the one drawn last (added text is drawn after the rest).
        added = min(by_tag.values(), key=lambda objs: (len(objs), -objs[0].order))
        mixed.append(
            _MixedFont(
                page=page_number,
                font=name,
                subsets={tag: len(objs) for tag, objs in by_tag.items()},
                added=added,
            )
        )
    return mixed


def analyze_pdf_fonts(data: bytes, *, max_pages: int) -> list[FraudFinding]:
    """A context finding when a page draws text with two subsets of one font."""
    if not data.lstrip().startswith(b"%PDF-"):
        return []
    mixed: list[_MixedFont] = []
    try:
        with PDFIUM_LOCK, closing(pdfium.PdfDocument(data)) as doc:
            for index in range(min(len(doc), max_pages)):
                with closing(doc[index]) as page:
                    mixed.extend(_mixed_fonts(page, index + 1))
    except (pdfium.PdfiumError, ValueError, RuntimeError):
        return []  # the visual check reports a PDF PDFium can't read
    if not mixed:
        return []
    first = mixed[0]
    example = next((d for d in first.added if d.text), first.added[0])
    return [
        FraudFinding(
            detector="pdf_fonts",
            code=PDF_FONT_SUBSETS_MIXED,
            severity="low",
            signal_class="contextual",
            signal_family="pdf_fonts",
            confidence=0.5,
            title="One font embedded twice on a page",
            detail=(
                f"Page {first.page}: {first.font} is embedded as {len(first.subsets)} subsets. "
                f"{example.text!r} is drawn with a second one, as text added by another program "
                "would be; some writers also do this on genuine files."
            ),
            page=first.page,
            bbox=example.bbox,
            evidence_data={
                "kind": "font_subsets",
                "fonts": [
                    {
                        "page": item.page,
                        "font": item.font,
                        "subsets": item.subsets,
                        "added_text": [
                            {"text": d.text, "bbox": list(d.bbox)}
                            for d in item.added[:_MAX_EXAMPLES]
                        ],
                    }
                    for item in mixed[:_MAX_EXAMPLES]
                ],
            },
        )
    ]
