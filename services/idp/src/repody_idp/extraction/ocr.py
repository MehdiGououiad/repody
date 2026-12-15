"""PP-OCRv6 small on the CPU, through RapidOCR (https://github.com/RapidAI/RapidOCR).

RapidOCR's defaults are this model on ONNX Runtime, with its files inside the wheel: nothing is
downloaded at run time. It reads Latin script, not Arabic.
"""

import math
import os
from functools import cache
from typing import Any

from PIL import Image
from rapidocr import RapidOCR
from rapidocr.utils.output import RapidOCROutput

from repody_idp.extraction.printed import Line
from repody_idp.settings import get_settings


@cache
def _engine(*, turn_lines: bool = True) -> RapidOCR:
    # ONNX Runtime's official builds send usage events to Microsoft unless this is set before it
    # loads, which RapidOCR does on first use. Documents' processing must not report anywhere.
    # https://github.com/microsoft/onnxruntime/blob/main/docs/Privacy.md#disabling-telemetry
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    threads = get_settings().ocr_threads
    return RapidOCR(
        params={
            "Global.log_level": "error",
            "Global.use_cls": turn_lines,
            "EngineConfig.onnxruntime.intra_op_num_threads": threads,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
    )


def read(image: Image.Image, page: int) -> list[Line]:
    """The text lines printed on one page image."""
    result = _engine()(image)
    if not isinstance(result, RapidOCROutput) or result.txts is None or result.boxes is None:
        return []
    width, height = image.size
    lines: list[Line] = []
    for text, corners in zip(result.txts, result.boxes, strict=True):
        xs = [float(x) / width for x, _ in corners]
        ys = [float(y) / height for _, y in corners]
        lines.append(Line(text, page, "ocr", (min(xs), min(ys), max(xs), max(ys))))
    return lines


def level_text(image: Image.Image) -> float:
    """How much text reads from left to right on ``image`` as it is, weighted by confidence."""
    result = _engine(turn_lines=False)(image)
    if not isinstance(result, RapidOCROutput) or result.txts is None or result.boxes is None:
        return 0.0
    return sum(
        len(text) * score
        for text, score, corners in zip(result.txts, result.scores or (), result.boxes, strict=True)
        if len(text) > 3 and score > 0.5 and _is_level(corners)
    )


def _is_level(corners: Any) -> bool:
    """Whether a line's longer side runs more across the page than down it."""
    (x0, y0), (x1, y1), (x2, y2) = corners[:3]
    across, down = max((x1 - x0, y1 - y0), (x2 - x1, y2 - y1), key=lambda side: math.hypot(*side))
    return abs(across) > abs(down)
