"""Unit tests for stateless IDP rendering, NuExtract prompt shaping, and all extraction P0 fixes."""

import asyncio
import base64
import io
import json
import threading
import tracemalloc
from typing import Any
from unittest.mock import AsyncMock

import httpx
import openai
import pytest
from PIL import Image
from tests.samples import HIDDEN, VISIBLE, pdf

from repody_common.document_templates import DocumentDef, ExpectedKind, SchemaField
from repody_idp.extraction import client as inference_client
from repody_idp.extraction import nuextract, ocr, pipeline, reader, render, verify
from repody_idp.extraction.errors import (
    ModelRequestError,
    PermanentExtractionError,
    UnreadableDocumentError,
)
from repody_idp.extraction.plan import first_calls
from repody_idp.extraction.pool import run_in_pool
from repody_idp.extraction.printed import Line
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
    assert "Document locale:" not in req["extra_body"]["chat_template_kwargs"]["instructions"]


def test_nuextract_locale_hint_for_date_and_number_schemas() -> None:
    date_doc = DocumentDef(
        id="stmt",
        document_type="BankStatement",
        schema=[
            SchemaField(name="issue_date", template_type="date"),
            SchemaField(name="total", template_type="number"),
        ],
    )
    ma_req = nuextract.structured_request(
        date_doc, "numind/NuExtract3", max_tokens=4096, locale="fr-MA"
    )
    ma_inst = ma_req["extra_body"]["chat_template_kwargs"]["instructions"]
    assert "Document locale: fr-MA." in ma_inst
    assert "DD/MM/YYYY" in ma_inst

    us_req = nuextract.structured_request(
        date_doc, "numind/NuExtract3", max_tokens=4096, locale="en-US"
    )
    assert "MM/DD/YYYY" in us_req["extra_body"]["chat_template_kwargs"]["instructions"]

    jp_req = nuextract.structured_request(
        date_doc, "numind/NuExtract3", max_tokens=4096, locale="ja-JP"
    )
    assert "YYYY-MM-DD" in jp_req["extra_body"]["chat_template_kwargs"]["instructions"]

    # Pure text schemas need no date/number locale hint.
    text_only = DocumentDef(
        id="memo",
        document_type="Memo",
        schema=[SchemaField(name="title", template_type="verbatim-string")],
    )
    text_req = nuextract.structured_request(
        text_only, "numind/NuExtract3", max_tokens=4096, locale="fr-MA"
    )
    assert "instructions" not in text_req["extra_body"]["chat_template_kwargs"]


def test_pdfium_lock_is_released_before_png_encoding(monkeypatch: pytest.MonkeyPatch) -> None:
    lock_states: list[bool] = []
    real_image_part = render.image_part

    def spy_image_part(image: Image.Image, *, remaining: int) -> dict[str, Any]:
        lock_states.append(render._PDFIUM.locked())
        return real_image_part(image, remaining=remaining)

    monkeypatch.setattr(render, "image_part", spy_image_part)
    parts = nuextract.page_parts(_pdf_bytes(pages=2), render.PDF, pages=range(2))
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
    parts = nuextract.page_parts(data, render.PDF, pages=range(1))
    monkeypatch.setattr(render, "MAX_ENCODED_BYTES", len(parts[0]["image_url"]["url"]))
    chat = AsyncMock()
    monkeypatch.setattr(inference_client, "chat", chat)
    doc = DocumentDef(id="md", markdown_extraction=True)
    with pytest.raises(UnreadableDocumentError, match="image limit"):
        await pipeline.extract(doc, data)
    chat.assert_not_awaited()


async def _render(data: bytes, pages: int) -> list[dict[str, Any]]:
    return await run_in_pool(
        reader.RENDER_POOL,
        lambda stopped: nuextract.page_parts(data, render.PDF, pages=range(pages), stopped=stopped),
    )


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
    first = asyncio.create_task(_render(data, 3))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        next_read = asyncio.create_task(_render(data, 1))
        await asyncio.sleep(0)
        assert not next_read.done()
    finally:
        release.set()
    assert len(await asyncio.wait_for(next_read, timeout=10)) == 1
    assert order == ["first released", "encoded", "encoded"]


TOTAL = DocumentDef(
    id="inv",
    document_type="Invoice",
    schema=[SchemaField(name="total", template_type="number")],
)


def _answers(monkeypatch: pytest.MonkeyPatch, text: str, *, truncated: bool = False) -> AsyncMock:
    chat = AsyncMock(return_value=inference_client.Reply(text=text, truncated=truncated))
    monkeypatch.setattr(inference_client, "chat", chat)
    return chat


async def test_each_value_is_checked_against_the_printed_text_with_one_model_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = DocumentDef(
        id="inv",
        document_type="Invoice",
        schema=[
            SchemaField(name="total", template_type="number"),
            SchemaField(name="tax", template_type="number"),
        ],
    )
    chat = _answers(monkeypatch, '{"total": 1418.9, "tax": 418.9}')
    monkeypatch.setattr(ocr, "read", lambda _image, page: [Line("1 418,90", page, "ocr")])

    result = await pipeline.extract(doc, pdf((VISIBLE, False), (VISIBLE, False)), page_limit=1)

    chat.assert_awaited_once()
    assert result.fields == {"total": 1418.9, "tax": 418.9}
    assert {key: check.status for key, check in result.checks.items()} == {
        "total": "confirmed",
        "tax": "mismatch",
    }
    assert result.unconfirmed == ["tax"]
    assert result.checks["total"].page == 1


@pytest.mark.parametrize(
    ("answer", "other_kind"),
    [
        ("payslip", None),
        ("bank statement", "bank_statement"),
        (["bank statement"], "bank_statement"),
        ("other", "other"),
        (None, None),
        ("something else", None),
    ],
)
async def test_another_kind_of_document_is_noticed(
    monkeypatch: pytest.MonkeyPatch, answer: str | list[str] | None, other_kind: str | None
) -> None:
    chat = _answers(monkeypatch, json.dumps({"total": 250.5, nuextract.KIND: answer}))
    monkeypatch.setattr(ocr, "read", lambda _image, page: [Line("250,50", page, "ocr")])
    doc = TOTAL.model_copy(update={"expected_kind": "payslip"})
    result = await pipeline.extract(doc, _png_bytes())
    assert chat.await_args is not None
    assert "identity document" in str(chat.await_args.args[0]["extra_body"])
    assert result.meta.other_kind == other_kind
    # The question is not one of the document's fields.
    assert (result.fields, result.meta.fields_extracted) == ({"total": 250.5}, 1)


FIRST, NEXT, NONE = nuextract.FIRST_PAGE, "next page of an invoice", "not an invoice"


def _bill_model(
    monkeypatch: pytest.MonkeyPatch, pages: list[tuple[str | None, str]], most_rows: int = 99
) -> list[list[str]]:
    """A model that reads a bill, and is cut off past ``most_rows`` pages of its table."""
    asked: list[list[str]] = []
    each = iter(pages)

    async def chat(request: dict[str, Any]) -> inference_client.Reply:
        wanted = json.loads(request["extra_body"]["chat_template_kwargs"]["template"])
        sent = sum(part["type"] == "image_url" for part in request["messages"][-1]["content"])
        asked.append([*wanted])
        data: dict[str, Any] = {"bank": "Atlas", "lines": [], nuextract.KIND: "invoice"}
        if nuextract.PAGE_ROLE in wanted:
            assert sent == 1
            data[nuextract.PAGE_NUMBER], data[nuextract.PAGE_ROLE] = next(each)
        text = json.dumps({key: data.get(key) for key in wanted})
        return inference_client.Reply(text, truncated="lines" in wanted and sent > most_rows)

    monkeypatch.setattr(inference_client, "chat", chat)
    monkeypatch.setattr(ocr, "read", lambda _image, _page: [])
    return asked


@pytest.mark.parametrize(
    ("pages", "count", "starts"),
    [
        pytest.param([("A-1", FIRST), ("A-2", FIRST), ("A-2", NEXT)], 2, [1, 2], id="two invoices"),
        pytest.param([("A-1", FIRST), ("A-2", FIRST), ("A-1", NEXT)], 2, [], id="mixed pages"),
        pytest.param([(None, NONE), ("A-1", FIRST), ("A-2", FIRST)], 2, [], id="a letter first"),
        pytest.param(
            [("A-1", FIRST), ("a -1", NEXT), (None, NEXT)], None, [], id="one long invoice"
        ),
        pytest.param([("A-1", NEXT), ("A-2", NEXT), ("A-3", NEXT)], 3, [], id="by number alone"),
        pytest.param([("A-1", FIRST), (None, FIRST), (None, NEXT)], 2, [], id="a number not read"),
        pytest.param([(None, FIRST), ("A-1", NEXT), (None, NONE)], None, [], id="number on page 2"),
        pytest.param([("A-1", FIRST), ("A-1", FIRST), (None, NONE)], None, [], id="two copies"),
    ],
)
async def test_several_invoices_in_a_file_are_noticed(
    monkeypatch: pytest.MonkeyPatch,
    pages: list[tuple[str | None, str]],
    count: int | None,
    starts: list[int],
) -> None:
    _bill_model(monkeypatch, pages)
    doc = STATEMENT.model_copy(update={"expected_kind": "invoice"})
    result = await pipeline.extract(doc, _pdf_bytes(pages=3))
    assert (result.meta.invoice_count, result.meta.invoice_starts) == (count, starts)
    # The questions are not among the document's fields.
    assert result.fields == {"bank": "Atlas", "lines": None}


@pytest.mark.parametrize("most_rows", [5, 1], ids=["read in parts", "cut off, then halved"])
async def test_every_page_of_a_long_bill_is_asked_about_once(
    monkeypatch: pytest.MonkeyPatch, most_rows: int
) -> None:
    monkeypatch.setattr(get_settings(), "pages_per_call", 2 if most_rows == 5 else 10)
    asked = _bill_model(monkeypatch, [(f"F-{at}", FIRST) for at in range(5)], most_rows)
    doc = STATEMENT.model_copy(update={"expected_kind": "invoice"})
    result = await pipeline.extract(doc, _pdf_bytes(pages=5))
    assert asked.count([nuextract.PAGE_NUMBER, nuextract.PAGE_ROLE]) == 5
    assert result.meta.invoice_count == 5
    assert result.meta.invoice_starts == [1, 2, 3, 4, 5]
    assert result.fields == {"bank": "Atlas", "lines": None}


@pytest.mark.parametrize("required", [False, True])
async def test_a_required_field_left_empty_needs_a_person(
    monkeypatch: pytest.MonkeyPatch, *, required: bool
) -> None:
    schema = [
        SchemaField(name="number", required=required),
        SchemaField(name="paid", template_type="boolean", required=required),
        SchemaField(
            name="seller",
            template_type="object",
            children=[SchemaField(name="tax_id", required=required)],
        ),
        SchemaField(
            name="lines",
            template_type="object-array",
            children=[SchemaField(name="label")],
            required=required,
        ),
    ]
    answer = {"number": " ", "paid": False, "seller": {"tax_id": None}, "lines": []}
    _answers(monkeypatch, json.dumps(answer))
    monkeypatch.setattr(ocr, "read", lambda _image, _page: [])
    result = await pipeline.extract(DocumentDef(id="d", schema=schema), _pdf_bytes())
    assert result.unconfirmed == (["lines", "number", "seller.tax_id"] if required else [])
    assert {check.reason for check in result.checks.values()} == (
        {"required"} if required else set()
    )


@pytest.mark.parametrize(
    ("kind", "pages", "asked"),
    [("invoice", 1, 0), ("invoice", 2, 2), ("bank_statement", 5, 0), (None, 5, 0)],
)
def test_only_the_pages_of_a_bill_are_asked_about(
    kind: ExpectedKind | None, pages: int, asked: int
) -> None:
    doc = TOTAL.model_copy(update={"expected_kind": kind})
    calls = first_calls(doc, pages, 4)
    assert [call.start for call in calls if call.fields == "page"] == [*range(asked)]
    assert calls[0].fields == "all"


def test_a_credit_note_or_a_receipt_passes_as_an_invoice() -> None:
    doc = TOTAL.model_copy(update={"expected_kind": "invoice"})
    assert nuextract.other_kind(doc, "credit note") is None
    assert nuextract.other_kind(doc, "receipt") is None
    assert nuextract.other_kind(doc, "quote") == "quote"


@pytest.mark.parametrize(
    "unasked",
    [
        TOTAL,
        DocumentDef(id="d", expected_kind="invoice", markdown_extraction=True),
        DocumentDef(id="d", expected_kind="invoice", schema=[SchemaField(name=nuextract.KIND)]),
    ],
)
def test_the_kind_is_not_asked_without_one_or_over_a_field(unasked: DocumentDef) -> None:
    assert nuextract.asking_kind(unasked) is unasked


async def test_pages_without_text_go_through_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    pages: list[int] = []

    def read(_image: Image.Image, page: int) -> list[Line]:
        pages.append(page)
        return [Line("Total 250,50", page, "ocr")]

    monkeypatch.setattr(ocr, "read", read)
    _answers(monkeypatch, '{"total": 250.5}')
    result = await pipeline.extract(TOTAL, pdf((VISIBLE, False), (None, True), (HIDDEN, True)))
    assert {*pages[:2]} == {2, 3}  # two at once
    assert pages[2:] == [1]  # then the page with its own text, to see what it shows
    assert result.checks["total"].source == "ocr"
    assert result.unconfirmed == []


async def test_a_value_missing_from_the_pdf_text_is_looked_up_in_the_picture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages: list[int] = []

    def read(_image: Image.Image, page: int) -> list[Line]:
        pages.append(page)
        return [Line("Total 250,50", page, "ocr")] if page == 2 else []

    monkeypatch.setattr(ocr, "read", read)
    _answers(monkeypatch, '{"total": 250.5}')
    result = await pipeline.extract(TOTAL, pdf((VISIBLE, False), (VISIBLE, True)))
    assert sorted(pages) == [1, 2]
    check = result.checks["total"]
    assert (check.status, check.source, check.page) == ("confirmed", "ocr", 2)


async def test_a_value_the_page_does_not_show_is_a_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The file's text says 1 418,90 and the page shows 250,50: both cannot be what a person saw."""
    doc = DocumentDef(
        id="inv",
        schema=[
            SchemaField(name="total", template_type="number"),
            SchemaField(name="tax", template_type="number"),
        ],
    )
    monkeypatch.setattr(ocr, "read", lambda _image, page: [Line("Total 250,50", page, "ocr")])
    _answers(monkeypatch, '{"total": 1418.9, "tax": 250.5}')
    result = await pipeline.extract(doc, pdf((VISIBLE, False)))
    assert result.unconfirmed == ["total"]


@pytest.mark.parametrize("trouble", ["fails", "is slow", "has too many pages"])
async def test_a_check_that_cannot_run_keeps_the_paid_answer_for_review(
    monkeypatch: pytest.MonkeyPatch, trouble: str
) -> None:
    release = threading.Event()

    def read(_image: Image.Image, _page: int) -> list[Line]:
        if trouble == "fails":
            raise RuntimeError("onnxruntime")
        release.wait(10)
        return []

    monkeypatch.setattr(ocr, "read", read)
    settings = get_settings()
    if trouble == "is slow":
        monkeypatch.setattr(settings, "ocr_timeout_seconds", 0.05)
    if trouble == "has too many pages":
        monkeypatch.setattr(settings, "ocr_max_pages", 1)
    chat = _answers(monkeypatch, '{"total": 250.5}')
    try:
        result = await pipeline.extract(TOTAL, _pdf_bytes(pages=2))
    finally:
        release.set()
    chat.assert_awaited_once()
    assert result.fields == {"total": 250.5}
    assert result.checks["total"].status == "not_checked"
    assert result.unconfirmed == ["total"]


async def test_pages_read_before_time_runs_out_still_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()

    def read(_image: Image.Image, page: int) -> list[Line]:
        if page == 2:
            release.wait(10)
        return [Line("Total 250,50", page, "ocr")]

    monkeypatch.setattr(ocr, "read", read)
    monkeypatch.setattr(get_settings(), "ocr_timeout_seconds", 0.5)
    doc = DocumentDef(
        id="inv",
        schema=[
            SchemaField(name="total", template_type="number"),
            SchemaField(name="tax", template_type="number"),
        ],
    )
    _answers(monkeypatch, '{"total": 250.5, "tax": 418.9}')
    try:
        result = await pipeline.extract(doc, _pdf_bytes(pages=2))
    finally:
        release.set()
    assert {key: check.status for key, check in result.checks.items()} == {
        "total": "confirmed",
        "tax": "not_checked",
    }


async def test_a_short_scan_does_not_wait_for_a_long_one(monkeypatch: pytest.MonkeyPatch) -> None:
    reading, release = threading.Barrier(get_settings().ocr_threads + 1), threading.Event()
    short_read, waited = threading.Event(), list[bool]()

    def read(_image: Image.Image, page: int) -> list[Line]:
        if not release.is_set():
            reading.wait(10)
            release.wait(10)
        elif page == 1:  # the short one's only page: the long one's was read before the release
            short_read.set()
        else:
            waited.append(short_read.wait(10))
        return [Line("Total 250,50", page, "ocr")]

    async def scan(length: int) -> None:
        result = await pipeline.extract(TOTAL, _pdf_bytes(pages=length))
        assert result.unconfirmed == []

    monkeypatch.setattr(ocr, "read", read)
    _answers(monkeypatch, '{"total": 250.5}')
    long = asyncio.create_task(scan(6))
    try:
        await asyncio.to_thread(reading.wait, 5)
        short = asyncio.create_task(scan(1))
        while verify._waiting.empty():  # noqa: ASYNC110 - its page joins the queue from a thread
            await asyncio.sleep(0.01)
    finally:
        release.set()
    await asyncio.gather(long, short)
    # The long one's other pages saw the short one read: it did not queue behind them.
    assert waited == [True] * (6 - get_settings().ocr_threads)


async def test_a_cut_off_answer_keeps_its_values_and_says_it_is_incomplete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = DocumentDef(
        id="inv",
        schema=[
            SchemaField(name="total", template_type="number"),
            SchemaField(name="tax", template_type="number"),
        ],
    )
    _answers(monkeypatch, '{"total": 1418.9, "tax"', truncated=True)
    result = await pipeline.extract(doc, pdf((VISIBLE, False)))
    assert result.meta.error == reader.TRUNCATED
    assert result.fields == {"total": 1418.9, "tax": None}
    assert result.checks["total"].status == "confirmed"


STATEMENT = DocumentDef(
    id="statement",
    document_type="Bank statement",
    expected_kind="bank_statement",
    schema=[
        SchemaField(name="bank", template_type="verbatim-string"),
        SchemaField(
            name="lines",
            template_type="object-array",
            children=[SchemaField(name="label", template_type="verbatim-string")],
        ),
    ],
)


def _statement_model(monkeypatch: pytest.MonkeyPatch, most_pages: int) -> list[tuple[str, int]]:
    """A model that reads one row a page, and is cut off past ``most_pages`` of rows."""
    asked: list[tuple[str, int]] = []

    async def chat(request: dict[str, Any]) -> inference_client.Reply:
        wanted = json.loads(request["extra_body"]["chat_template_kwargs"]["template"])
        pages = sum(part["type"] == "image_url" for part in request["messages"][-1]["content"])
        asked.append(("+".join(wanted), pages))
        # The first part answers last: the rows still come out in page order.
        await asyncio.sleep(0.05 if len(asked) == 2 else 0)
        rows = [{"label": "CB"}] * min(pages, most_pages)
        data = {"bank": "Atlas", "lines": rows, nuextract.KIND: "bank statement"}
        text = json.dumps({key: data[key] for key in wanted})
        return inference_client.Reply(text, truncated="lines" in wanted and pages > most_pages)

    monkeypatch.setattr(inference_client, "chat", chat)
    monkeypatch.setattr(ocr, "read", lambda _image, _page: [])
    return asked


async def test_a_long_table_is_read_in_parts_and_keeps_equal_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "pages_per_call", 2)
    asked = _statement_model(monkeypatch, most_pages=2)
    result = await pipeline.extract(STATEMENT, _pdf_bytes(pages=5))
    assert sorted(asked) == [("bank+document_kind", 5), ("lines", 1), ("lines", 2), ("lines", 2)]
    assert result.fields == {"bank": "Atlas", "lines": [{"label": "CB"}] * 5}
    assert result.meta.error is None
    assert result.meta.pages_sent == 5  # each page counts once


async def test_a_table_cut_off_is_read_again_in_halves(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _statement_model(monkeypatch, most_pages=1)
    result = await pipeline.extract(STATEMENT, _pdf_bytes(pages=3))
    assert asked[0] == ("bank+lines+document_kind", 3)
    assert sorted(asked[1:]) == [
        ("bank+document_kind", 3),
        ("lines", 1),
        ("lines", 1),
        ("lines", 1),
        ("lines", 2),
    ]
    assert result.fields["lines"] == [{"label": "CB"}] * 3
    assert result.meta.error is None


async def test_the_model_gets_the_own_text_of_pages_that_hide_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ocr, "read", lambda _image, page: [Line("Total 250,50", page, "ocr")])
    chat = _answers(monkeypatch, '{"total": 250.5}')

    def sent() -> list[str]:
        content = chat.call_args.args[0]["messages"][-1]["content"]
        return [part["text"] for part in content if part["type"] == "text"]

    await pipeline.extract(TOTAL, pdf((VISIBLE, False), (None, True)))
    (text,) = sent()
    assert text.count("Ligne") == 30
    await pipeline.extract(TOTAL, pdf((None, True), (HIDDEN, True)))
    assert sent() == []


async def test_a_text_that_might_not_fit_the_context_is_left_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ocr, "read", lambda _image, page: [Line("Total 250,50", page, "ocr")])
    chat = _answers(monkeypatch, '{"total": 250.5}')
    cfg = get_settings()

    async def kinds() -> list[str]:
        await pipeline.extract(TOTAL, pdf((VISIBLE, False)))
        return [part["type"] for part in chat.call_args.args[0]["messages"][-1]["content"]]

    monkeypatch.setattr(cfg, "inference_context_tokens", 8_000)
    assert await kinds() == ["image_url", "text"]
    # The page's image still fits.
    monkeypatch.setattr(cfg, "inference_context_tokens", 3_600)
    assert await kinds() == ["image_url"]


async def test_extract_markdown_and_caps_pages_to_page_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = DocumentDef(id="md", document_type="Doc", markdown_extraction=True)
    seen_parts: list[int] = []

    async def fake_chat(req: dict[str, Any]) -> inference_client.Reply:
        seen_parts.append(len(req["messages"][-1]["content"]))
        return inference_client.Reply(text="# Page 1", truncated=False)

    monkeypatch.setattr(inference_client, "chat", fake_chat)
    meta = (await pipeline.extract(doc, _pdf_bytes(pages=4), page_limit=2)).meta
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


async def test_a_failed_model_call_stops_the_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    reading = threading.Event()
    release = threading.Event()
    pages: list[int] = []

    def read(_image: Image.Image, page: int) -> list[Line]:
        pages.append(page)
        reading.set()
        release.wait(10)
        return []

    async def refuse(_req: dict[str, Any]) -> inference_client.Reply:
        assert await asyncio.to_thread(reading.wait, 5)
        req = httpx.Request("POST", "http://vllm.test/v1/chat/completions")
        resp: Any = httpx.Response(400, request=req)
        raise openai.BadRequestError("bad prompt", response=resp, body=None)

    monkeypatch.setattr(ocr, "read", read)
    monkeypatch.setattr(inference_client, "chat", refuse)
    data = _pdf_bytes(pages=3)
    try:
        with pytest.raises(ModelRequestError) as exc_info:
            await pipeline.extract(TOTAL, data)
    finally:
        release.set()
    assert exc_info.value.non_retryable is True
    # The pages being read end; the third never starts.
    at_once = get_settings().ocr_threads
    loop = asyncio.get_running_loop()
    met = threading.Barrier(at_once)
    await asyncio.gather(
        *(loop.run_in_executor(verify._OCR_POOL, met.wait, 10) for _ in range(at_once))
    )
    assert set(pages) <= {1, 2}


async def test_concurrent_documents_stay_within_the_image_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "inference_context_tokens", 131_072)
    monkeypatch.setattr(ocr, "read", lambda _image, page: [Line("420,00", page, "ocr")])
    encoded_sizes: list[int] = []

    async def fake_chat(req: dict[str, Any]) -> inference_client.Reply:
        content = req["messages"][-1]["content"]
        images = [part for part in content if part["type"] == "image_url"]
        encoded_sizes.append(sum(len(part["image_url"]["url"]) for part in images))
        await asyncio.sleep(0.01)
        return inference_client.Reply(text='{"total": 420.0}', truncated=False)

    monkeypatch.setattr(inference_client, "chat", fake_chat)
    data = _pdf_bytes(pages=2)

    tracemalloc.start()
    try:
        results = await asyncio.gather(*(pipeline.extract(TOTAL, data) for _ in range(4)))
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert len(encoded_sizes) == 4
    assert all(size <= render.MAX_ENCODED_BYTES for size in encoded_sizes)
    # Four slots must stay well below the 96 MiB image-URL ceiling.
    assert peak_bytes < 96 * 1024 * 1024
    assert all(r.unconfirmed == [] and r.meta.pages_sent == 2 for r in results)


@pytest.mark.parametrize(
    "corrupt",
    [
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRtruncated",
        b"\xff\xd8\xff\xe0\x00\x10JFIFtruncated",
        b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\n%%EOF",
    ],
)
async def test_malformed_and_oversize_images_fail_or_clamp_within_bounds(
    monkeypatch: pytest.MonkeyPatch, corrupt: bytes
) -> None:
    doc = DocumentDef(id="md", document_type="Doc", markdown_extraction=True)
    chat = AsyncMock()
    monkeypatch.setattr(inference_client, "chat", chat)

    with pytest.raises(UnreadableDocumentError):
        await pipeline.extract(doc, corrupt)
    chat.assert_not_awaited()

    # Decompression bomb guard refuses oversized images before decoding or model calls.
    bomb_png = _png_bytes((200, 100))
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 2_000)
    assert render.inspect(io.BytesIO(bomb_png), max_pages=1) is None
    with pytest.raises(UnreadableDocumentError, match="could not be opened"):
        await pipeline.extract(doc, bomb_png)
    chat.assert_not_awaited()


def test_oversize_dimension_image_clamps_within_render_limits() -> None:
    buf = io.BytesIO()
    Image.new("RGB", (9000, 100), "white").save(buf, format="PNG")
    with render.open_image(buf.getvalue()) as upright:
        assert max(upright.size) <= render.MAX_RENDER_DIM
        assert upright.width * upright.height <= render.MAX_RENDER_PIXELS
        with render.model_image(upright) as resized:
            assert max(resized.size) <= render.MAX_RENDER_DIM
            assert resized.width * resized.height <= render.MAX_RENDER_PIXELS


async def test_extract_cancellation_mid_render_skips_model_and_preserves_render_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = threading.Event()
    release = threading.Event()
    real_image_part = render.image_part

    def slow_first_page(image: Image.Image, *, remaining: int) -> dict[str, Any]:
        if not entered.is_set():
            entered.set()
            if not release.wait(10):
                raise TimeoutError
        return real_image_part(image, remaining=remaining)

    monkeypatch.setattr(render, "image_part", slow_first_page)
    chat = AsyncMock(return_value=inference_client.Reply(text="# ok", truncated=False))
    monkeypatch.setattr(inference_client, "chat", chat)
    doc = DocumentDef(id="md", document_type="Doc", markdown_extraction=True)
    pdf = _pdf_bytes(pages=3)

    cancelled_task = asyncio.create_task(pipeline.extract(doc, pdf))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        cancelled_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled_task
    finally:
        release.set()

    chat.assert_not_awaited()
    result = await asyncio.wait_for(pipeline.extract(doc, _pdf_bytes(pages=1)), timeout=10)
    assert result.meta.pages_sent == 1
    chat.assert_awaited_once()
