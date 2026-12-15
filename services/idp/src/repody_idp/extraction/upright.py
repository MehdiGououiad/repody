"""Find the pages that were scanned or photographed sideways or upside down.

PaddleOCR's page-direction model (https://huggingface.co/PaddlePaddle/PP-LCNet_x1_0_doc_ori_onnx)
proposes a quarter turn. It is sometimes wrong, and as sure as when it is right: it turns upright
pages, and takes one side for the other. So OCR decides between the page as it is, the proposed turn
and its opposite: the one where it reads the most level text.

The model runs on ONNX Runtime, as OCR does, with the steps of its ``inference.yml``: the
``paddleocr`` package would bring pandas, modelscope and a client for Baidu's cloud for this one call.

A smaller tilt is left alone: on real photos, straightening it did not help the model.
"""

from collections.abc import Sequence
from functools import cache
from pathlib import Path
from threading import Event

import numpy as np
import onnxruntime
from PIL import Image

from repody_idp.extraction import ocr, render
from repody_idp.settings import get_settings

MODEL = Path(__file__).parent / "models" / "PP-LCNet_x1_0_doc_ori.onnx"
SHORT_SIDE = 256
CROP = 224
MEAN = np.array([0.485, 0.456, 0.406], np.float32)
STD = np.array([0.229, 0.224, 0.225], np.float32)
DIRECTIONS = (0, 90, 180, 270)

COMPARED_PIXELS = 1600  # the longest side of the two pages OCR compares


@cache
def _session() -> onnxruntime.InferenceSession:
    options = onnxruntime.SessionOptions()
    options.log_severity_level = 3  # errors
    options.intra_op_num_threads = get_settings().ocr_threads
    options.inter_op_num_threads = 1
    return onnxruntime.InferenceSession(
        str(MODEL), sess_options=options, providers=["CPUExecutionProvider"]
    )


def _direction(image: Image.Image) -> int:
    """The degrees, counter-clockwise, that the model says put ``image`` upright."""
    scale = SHORT_SIDE / min(image.size)
    size = (round(image.width * scale), round(image.height * scale))
    small = image.convert("RGB").resize(size, Image.Resampling.BILINEAR)
    left, top = (small.width - CROP) // 2, (small.height - CROP) // 2
    pixels = np.asarray(small.crop((left, top, left + CROP, top + CROP)), np.float32) / 255
    batch = ((pixels - MEAN) / STD).transpose(2, 0, 1)[np.newaxis]
    (scores,) = _session().run(None, {_session().get_inputs()[0].name: batch})
    return DIRECTIONS[int(np.argmax(np.asarray(scores)))]


def turns(data: bytes, mime: str, pages: Sequence[int], stopped: Event) -> dict[int, int]:
    """The degrees, counter-clockwise, that put each turned page of ``pages`` (from 0) upright."""
    found: dict[int, int] = {}
    for page, image in zip(
        pages, render.page_images(data, mime, pages, stopped=stopped), strict=True
    ):
        with image:
            if degrees := _turn(image):
                found[page] = degrees
    return found


def _turn(image: Image.Image) -> int:
    degrees = _direction(image)
    if not degrees:
        return 0
    page = image.copy()
    page.thumbnail((COMPARED_PIXELS, COMPARED_PIXELS))
    # As it is first: a turn must read better than that, not as well.
    ways = dict.fromkeys((0, degrees, (degrees + 180) % 360))
    return max(ways, key=lambda way: ocr.level_text(render.turned(page, way)))
