"""Pages scanned sideways or upside down are turned before they are read."""

import io
from threading import Event
from typing import Any
from unittest.mock import AsyncMock

import pytest
from PIL import Image, ImageDraw, ImageFont

from repody_common.document_templates import DocumentDef, SchemaField
from repody_idp.extraction import client, pipeline, upright, verify
from repody_idp.extraction.client import Reply


def _invoice() -> Image.Image:
    page = Image.new("RGB", (1240, 1754), "white")
    draw = ImageDraw.Draw(page)
    font = ImageFont.load_default(36)
    draw.text((90, 80), "FACTURE F2024-0286", fill="black", font=ImageFont.load_default(60))
    for row in range(14):
        draw.text((90, 300 + 70 * row), f"Prestation de conseil numero {row}", "black", font)
        draw.text((950, 300 + 70 * row), f"{row + 1} 418,90", "black", font)
    draw.text((700, 1400), "Total TTC 30 144,98", "black", font)
    return page


def _png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


@pytest.mark.parametrize("shown", [0, 90, 180, 270])
def test_a_turned_page_is_found_and_an_upright_one_left_alone(shown: int) -> None:
    data = _png(_invoice().rotate(-shown, expand=True))
    assert upright.turns(data, "image/png", [0], Event()) == ({0: shown} if shown else {})


def test_a_turn_the_ocr_does_not_confirm_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(upright, "_direction", lambda _: 180)
    assert upright.turns(_png(_invoice()), "image/png", [0], Event()) == {}


@pytest.mark.parametrize("shown", [90, 270])
def test_the_wrong_side_is_corrected_by_the_ocr(
    shown: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(upright, "_direction", lambda _: 360 - shown)
    data = _png(_invoice().rotate(-shown, expand=True))
    assert upright.turns(data, "image/png", [0], Event()) == {0: shown}


@pytest.mark.parametrize("shown", [90, 180, 270])
async def test_the_model_gets_the_page_upright_and_the_box_fits_the_upload(
    shown: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[dict[str, Any]] = []

    async def chat(request: dict[str, Any]) -> Reply:
        sent.append(request)
        return Reply('{"total": 30144.98}', truncated=False)

    monkeypatch.setattr(client, "chat", AsyncMock(side_effect=chat))
    doc = DocumentDef(id="d", schema=[SchemaField(name="total", template_type="number")])
    report = await pipeline.extract(doc, _png(_invoice().rotate(-shown, expand=True)))

    check = report.checks["total"]
    assert check.status == "confirmed"
    assert check.box is not None
    # The total is at the bottom right of the upright page.
    left, top, right, bottom = check.box
    x, y = (left + right) / 2, (top + bottom) / 2
    along, down = {90: (y, 1 - x), 180: (1 - x, 1 - y), 270: (1 - y, x)}[shown]
    assert 0.5 < along < 0.9
    assert 0.78 < down < 0.84
    assert len(sent) == 1


async def test_a_failure_to_find_the_direction_reads_the_page_as_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_: object) -> dict[int, int]:
        raise RuntimeError

    monkeypatch.setattr(upright, "turns", broken)
    own = verify.OwnText([], [0], [], {})
    source = pipeline.Source(_png(_invoice()), "image/png", 1, 1, (3_000_000,))
    assert await verify.find_turns(source, own, 20) == {}
