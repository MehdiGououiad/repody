"""Find the pages that were scanned or photographed sideways or upside down.

PaddleOCR's page-direction classifier proposes a quarter turn, through RapidOrientation
(https://github.com/RapidAI/RapidOrientation). It is sometimes wrong, and as sure as when it is
right: on long receipts and on pages in Arabic only. So a page is turned only when OCR also reads
more level text on the turned page. Measured on 202 upright and 46 turned pages: no mistake.

A smaller tilt is left alone: on real photos, straightening it did not help the model.
"""

import os
from collections.abc import Sequence
from functools import cache
from threading import Event

import numpy as np
from PIL import Image
from rapid_orientation import RapidOrientation

from repody_idp.extraction import ocr, render

COMPARED_PIXELS = 1600  # the longest side of the two pages OCR compares


@cache
def _classifier() -> RapidOrientation:
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"  # see ocr.py
    return RapidOrientation()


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
    degrees = int(_classifier()(np.asarray(image.convert("RGB"))[:, :, ::-1])[0])
    if not degrees:
        return 0
    page = image.copy()
    page.thumbnail((COMPARED_PIXELS, COMPARED_PIXELS))
    turned = render.turned(page, degrees)
    return degrees if ocr.level_text(turned) > ocr.level_text(page) else 0
