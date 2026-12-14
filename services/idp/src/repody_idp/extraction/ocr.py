"""PP-OCRv6 small on the CPU, through RapidOCR (https://github.com/RapidAI/RapidOCR).

RapidOCR's defaults are this model on ONNX Runtime, with its files inside the wheel: nothing is
downloaded at run time. It reads Latin script, not Arabic.
"""

import os
from functools import cache

from PIL import Image
from rapidocr import RapidOCR
from rapidocr.utils.output import RapidOCROutput

from repody_idp.extraction.printed import Line
from repody_idp.settings import get_settings


@cache
def _engine() -> RapidOCR:
    # ONNX Runtime's official builds send usage events to Microsoft unless this is set before it
    # loads, which RapidOCR does on first use. Documents' processing must not report anywhere.
    # https://github.com/microsoft/onnxruntime/blob/main/docs/Privacy.md#disabling-telemetry
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    threads = get_settings().ocr_threads
    return RapidOCR(
        params={
            "Global.log_level": "error",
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
