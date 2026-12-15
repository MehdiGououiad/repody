"""The text printed on a document, line by line, read without the model that extracts from it.

A PDF page with visible text gives its own (pdf-inspector), and OCR (``ocr``) reads every page.
"""

from collections.abc import Iterable
from dataclasses import dataclass

import pdf_inspector

from repody_common.contracts import CheckSource

INVISIBLE_MODES = (3, 7)  # PDF text render modes that paint no glyph
PRINTED_ITEMS = ("text", "form_field")  # not image placeholders ("[Image: Im1]") or link addresses

type Box = tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class Line:
    text: str
    page: int  # from 1
    source: CheckSource
    box: Box | None = None  # left, top, right, bottom, as shares of the page's width and height


def pdf_lines(
    data: bytes, pages: Iterable[int], sizes: dict[int, tuple[float, float]]
) -> list[Line]:
    """The visible text of ``pages`` (from 1). ``sizes``: width and height of the upright ones.

    A page drawn or displayed turned has its positions in another frame: its lines get no box.
    """
    wanted = set(pages)
    if not wanted:
        return []
    found = pdf_inspector.extract_text_with_positions_and_rotations_bytes(data)
    turned = {frame.page for frame in found.page_rotations}
    lines: list[Line] = []
    for item in found.items:
        painted = item.item_type in PRINTED_ITEMS and item.render_mode not in INVISIBLE_MODES
        if item.page not in wanted or not painted or not item.text.strip():
            continue
        size = None if item.page in turned or item.rotation else sizes.get(item.page)
        box = None
        if size is not None:
            width, height = size
            # pdf-inspector measures up from the bottom of the page, to the text's baseline.
            box = (
                item.x / width,
                1 - (item.y + item.height) / height,
                (item.x + item.width) / width,
                1 - item.y / height,
            )
        lines.append(Line(item.text, item.page, "pdf_text", box))
    return lines
