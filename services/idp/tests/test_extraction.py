"""Unit tests for stateless IDP rendering, NuExtract prompt shaping, and all extraction P0 fixes."""

import asyncio
import base64
import io
import threading
from typing import Any
from unittest.mock import AsyncMock

import httpx
import openai
import pytest
from PIL import Image

from repody_common.document_templates import DocumentDef, SchemaField
from repody_idp.extraction import client as inference_client
from repody_idp.extraction import nuextract, pipeline, render
from repody_idp.extraction.errors import (
    ModelRequestError,
    PermanentExtractionError,
    UnreadableDocumentError,
)
from repody_idp.settings import get_settings


def _png_bytes(size: tuple[int, int] = (200, 100)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, "white").save(out, format="PNG")
    return out.getvalue()


def _pdf_bytes(pages: int = 1) -> bytes:
    # Minimal valid multi-page PDF via Pillow (no extra PDF writer dependency in repody-idp).
    imgs = [Image.new("RGB", (300, 400), "white") for _ in range(pages)]
    out = io.BytesIO()
    imgs[0].save(out, format="PDF", save_all=True, append_images=imgs[1:])
    return out.getvalue()


def test_nuextract_template_and_answer_budget() -> None:
    doc = DocumentDef(
        id="inv",
        document_type="Invoice",
        schema=[
            SchemaField(name="total", template_type="number", description="Grand total"),
            SchemaField(name="currency", template_type="enum", enum_values=["EUR", "USD"]),
        ],
        extraction_instructions="Extract invoice header.",
    )
    req = nuextract.structured_request(doc, "numind/NuExtract3", max_tokens=16384)
    assert req["max_tokens"] == nuextract.TOKENS_PER_FIELD * 3
    assert (
        '"currency": [\n        "EUR",\n        "USD"\n    ]'
        in req["extra_body"]["chat_template_kwargs"]["template"]
    )
    assert "Field guidance:" in req["extra_body"]["chat_template_kwargs"]["instructions"]


def test_pdfium_lock_is_released_before_png_encoding(monkeypatch: pytest.MonkeyPatch) -> None:
    lock_states: list[bool] = []
    real_image_part = render.image_part

    def spy_image_part(image: Image.Image, *, remaining: int) -> dict[str, Any]:
        lock_states.append(render._PDFIUM.locked())
        return real_image_part(image, remaining=remaining)

    monkeypatch.setattr(render, "image_part", spy_image_part)
    parts, total = render.pdf_page_parts(_pdf_bytes(pages=2), max_pages=2)
    assert total == 2
    assert len(parts) == 2
    assert lock_states == [False, False]


@pytest.mark.parametrize("pixel", [(128, 128, 128), (128, 129, 128), (128, 128, 127)])
def test_image_part_preserves_even_one_colored_pixel(pixel: tuple[int, int, int]) -> None:
    with Image.new("RGB", (64, 64), "white") as original:
        original.putpixel((63, 63), pixel)
        url = render.image_part(original)["image_url"]["url"]
        png = base64.b64decode(url.split(",", 1)[1], validate=True)
        with Image.open(io.BytesIO(png)) as decoded:
            assert decoded.mode == ("L" if len(set(pixel)) == 1 else "RGB")
            assert decoded.convert("RGB").tobytes() == original.tobytes()


def test_encoded_budget_counts_png_prefix_and_base64_padding() -> None:
    with Image.effect_noise((256, 256), 100) as noise:
        encoded = render.image_part(noise)
        size = len(encoded["image_url"]["url"])
        assert render.image_part(noise, remaining=size) == encoded
        with pytest.raises(UnreadableDocumentError, match="image limit"):
            render.image_part(noise, remaining=size - 1)


async def test_cumulative_pdf_overflow_sends_no_partial_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = _pdf_bytes(pages=2)
    parts, _ = render.pdf_page_parts(data, max_pages=1)
    monkeypatch.setattr(render, "MAX_ENCODED_BYTES", len(parts[0]["image_url"]["url"]))
    chat = AsyncMock()
    monkeypatch.setattr(inference_client, "chat", chat)
    doc = DocumentDef(id="md", markdown_extraction=True)
    with pytest.raises(UnreadableDocumentError, match="image limit"):
        await pipeline.extract(doc, data)
    chat.assert_not_awaited()


async def test_cancelled_pdf_stops_between_pages_and_keeps_native_capacity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = threading.Event()
    release = threading.Event()
    order: list[str] = []
    encode = render.image_part

    def paused(image: Image.Image, *, remaining: int) -> dict[str, Any]:
        if not entered.is_set():
            entered.set()
            if not release.wait(10):
                raise TimeoutError
            order.append("first released")
        order.append("encoded")
        return encode(image, remaining=remaining)

    monkeypatch.setattr(render, "image_part", paused)
    data = _pdf_bytes(pages=3)
    first = asyncio.create_task(pipeline._render_parts(data, render.PDF, 3))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        next_read = asyncio.create_task(pipeline._render_parts(data, render.PDF, 1))
        await asyncio.sleep(0)
        assert not next_read.done()
    finally:
        release.set()
    parts, total = await asyncio.wait_for(next_read, timeout=10)
    assert len(parts) == 1
    assert total == 3
    assert order == ["first released", "encoded", "encoded"]


async def test_extract_structured_with_second_read_agreement_and_disagreement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = DocumentDef(
        id="inv",
        document_type="Invoice",
        schema=[SchemaField(name="total", template_type="number")],
    )
    settings = get_settings()
    monkeypatch.setattr(settings, "second_read", "all")

    replies = [
        inference_client.Reply(text='{"total": 120.0}', truncated=False),
        inference_client.Reply(text='{"total": 120}', truncated=False),
    ]

    async def fake_chat(_req: dict[str, Any]) -> inference_client.Reply:
        return replies.pop(0)

    monkeypatch.setattr(inference_client, "chat", fake_chat)
    fields, meta = await pipeline.extract(doc, _png_bytes())
    assert [(f.key, f.value) for f in fields] == [("total", 120.0)]
    assert meta.second_read == "agreed"
    assert meta.unconfirmed == {}

    replies = [
        inference_client.Reply(text='{"total": 120.0}', truncated=False),
        inference_client.Reply(text='{"total": 999.0}', truncated=False),
    ]
    _, meta2 = await pipeline.extract(doc, _png_bytes())
    assert meta2.second_read == "disagreed"
    assert meta2.unconfirmed == {"total": 999.0}


async def test_extract_markdown_and_caps_pages_to_page_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = DocumentDef(id="md", document_type="Doc", markdown_extraction=True)
    seen_parts: list[int] = []

    async def fake_chat(req: dict[str, Any]) -> inference_client.Reply:
        seen_parts.append(len(req["messages"][-1]["content"]))
        return inference_client.Reply(text="# Page 1", truncated=False)

    monkeypatch.setattr(inference_client, "chat", fake_chat)
    _, meta = await pipeline.extract(doc, _pdf_bytes(pages=4), page_limit=2)
    assert seen_parts == [2]
    assert meta.pages_rendered == 4
    assert meta.pages_sent == 2
    assert meta.markdown_text == "# Page 1"


async def test_preflight_rejects_unreadable_file_and_context_overflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = DocumentDef(id="md", document_type="Doc", markdown_extraction=True)
    called = False

    async def fail_if_called(_req: dict[str, Any]) -> inference_client.Reply:
        nonlocal called
        called = True
        return inference_client.Reply(text="ok", truncated=False)

    monkeypatch.setattr(inference_client, "chat", fail_if_called)

    with pytest.raises(PermanentExtractionError, match="could not be opened"):
        await pipeline.extract(doc, b"not-a-pdf-or-image")
    assert called is False

    settings = get_settings()
    monkeypatch.setattr(settings, "inference_context_tokens", 100)
    sample = _png_bytes()
    with pytest.raises(PermanentExtractionError, match="context limit"):
        await pipeline.extract(doc, sample)
    assert called is False


async def test_check_task_is_cancelled_and_awaited_when_first_read_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = DocumentDef(
        id="inv",
        document_type="Invoice",
        schema=[SchemaField(name="total", template_type="number")],
    )
    settings = get_settings()
    monkeypatch.setattr(settings, "second_read", "all")

    check_started = asyncio.Event()
    check_cancelled = asyncio.Event()
    calls = 0

    async def fake_chat(_req: dict[str, Any]) -> inference_client.Reply:
        nonlocal calls
        calls += 1
        if calls == 1:
            await check_started.wait()
            req = httpx.Request("POST", "http://vllm.test/v1/chat/completions")
            resp: Any = httpx.Response(400, request=req)
            raise openai.BadRequestError("bad prompt", response=resp, body=None)
        check_started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            check_cancelled.set()
            raise
        return inference_client.Reply(text="{}", truncated=False)

    monkeypatch.setattr(inference_client, "chat", fake_chat)
    sample = _png_bytes()

    with pytest.raises(ModelRequestError) as exc_info:
        await pipeline.extract(doc, sample)

    assert exc_info.value.non_retryable is True
    assert check_cancelled.is_set()
