"""The stages of one extraction: plan -> read with the model, and the printed text -> finish.

The worker runs each stage as its own Hatchet task, so a failed one is retried without repeating
the others; ``extract`` runs them in this process. Every document is inspected before calling the
GPU: locked PDFs, invalid files, and documents exceeding ``IDP_INFERENCE_CONTEXT_TOKENS`` fail fast
as permanent errors. OCR reads while the model works, so the check adds little time, and nothing
that goes wrong with it fails or repeats a paid extraction.
"""

import asyncio
import io
from collections.abc import Coroutine, Sequence
from datetime import UTC, datetime
from typing import Any

import structlog

from repody_common.contracts import ExtractionMeta, IdpDocumentExtraction, ValueCheck
from repody_common.document_templates import DocumentDef
from repody_idp.extraction import checks, reader, render, routing, verify
from repody_idp.extraction.errors import UnreadableDocumentError
from repody_idp.extraction.fields import leaf_values
from repody_idp.extraction.plan import Call, Plan, first_calls, in_rounds
from repody_idp.extraction.reader import Answer
from repody_idp.extraction.verify import PrintedText
from repody_idp.settings import get_settings

log = structlog.get_logger(__name__)

MAX_TEXT_CHARS = 80_000


async def make_plan(
    doc: DocumentDef, data: bytes, *, page_limit: int | None = None, locale: str | None = None
) -> Plan:
    """Validate the file, and decide how to read it. The bytes decide its type, not a MIME type."""
    started_at, cfg = datetime.now(UTC), get_settings()
    most = min(cfg.max_pages_per_document, page_limit or cfg.max_pages_per_document)
    info = await asyncio.to_thread(_inspect, doc, data, most, locale)
    sent = min(info.pages, most)
    routes = await asyncio.to_thread(routing.page_routes, data, info.mime, sent)
    with_text = [route.page for route in routes if route.has_text]
    pictures = [route.page for route in routes if not route.has_text]
    log.info(
        "pages_routed",
        pages_with_text=len(with_text),
        pages_to_ocr=len(pictures),
        reasons=sorted({route.reason for route in routes if route.reason}),
    )
    return Plan(
        started_at=started_at,
        mime=info.mime,
        pages=info.pages,
        pages_sent=sent,
        page_pixels=list(info.page_pixels),
        text_pages=with_text,
        turns=await verify.find_turns(data, info.mime, pictures, cfg.ocr_max_pages),
        calls=first_calls(doc, sent, cfg.pages_per_call),
    )


def _inspect(doc: DocumentDef, data: bytes, most: int, locale: str | None) -> render.FileInfo:
    """Validate source bytes, page limit, and context token budget before invoking the model."""
    cfg = get_settings()
    try:
        info = render.inspect(io.BytesIO(data), max_pages=most)
    except render.LockedPdfError as exc:
        raise UnreadableDocumentError(str(exc)) from exc
    if info is None or info.pages <= 0:
        raise UnreadableDocumentError(
            "The file could not be opened as a supported PDF, PNG, JPEG, or WebP document."
        )
    if cfg.inference_context_tokens is not None:
        request = reader.request_for(reader.asking(doc), cfg, locale=locale)
        estimated = reader.request_tokens(request, info.page_pixels)
        if estimated > cfg.inference_context_tokens:
            raise UnreadableDocumentError(
                f"Document requires ~{estimated} tokens, exceeding the configured "
                f"{cfg.inference_context_tokens}-token model context limit."
            )
    return info


def finish(
    doc: DocumentDef, plan: Plan, answers: Sequence[tuple[Call, Answer]], printed: PrintedText
) -> IdpDocumentExtraction:
    """The document's fields, the check of each value, and metadata."""
    answer = reader.merged(doc, answers)
    fields = leaf_values(doc.schema_fields, answer.data) if doc.schema_fields else {}
    if answer.credit_note:
        fields = checks.with_printed_signs(doc.schema_fields, fields, printed.lines)
    text = answer.text[:MAX_TEXT_CHARS] or None
    meta = ExtractionMeta(
        extraction_ms=int((datetime.now(UTC) - plan.started_at).total_seconds() * 1000),
        fields_extracted=sum(value is not None for value in fields.values()),
        pages_rendered=plan.pages,
        pages_sent=plan.pages_sent,
        raw_text=text if doc.schema_fields else None,
        markdown_text=None if doc.schema_fields else text,
        other_kind=answer.other_kind,
        invoice_count=answer.invoice_count if answer.invoice_count > 1 else None,
        invoice_starts=answer.invoice_starts,
        error=answer.error,
    )
    found: dict[str, ValueCheck] = {}
    if doc.schema_fields:
        found = verify.check(doc.schema_fields, fields, printed, credit_note=answer.credit_note)
    result = IdpDocumentExtraction(fields=fields, checks=found, meta=meta)
    log.info(
        "document_extracted",
        document_type=doc.document_type,
        ms=meta.extraction_ms,
        fields=meta.fields_extracted,
        pages=meta.pages_sent,
        calls=len(answers),
        error=meta.error,
        other_kind=meta.other_kind,
        invoice_count=meta.invoice_count,
        checked=len(found),
        unconfirmed=len(result.unconfirmed),
    )
    return result


async def extract(
    doc: DocumentDef, data: bytes, *, page_limit: int | None = None, locale: str | None = None
) -> IdpDocumentExtraction:
    """Every stage in this process."""
    plan = await make_plan(doc, data, page_limit=page_limit, locale=locale)
    answers: dict[Call, Answer] = {}

    async def read(calls: list[Call]) -> list[bool]:
        found = await _together(
            [reader.read(doc, data, plan, call, locale=locale) for call in calls]
        )
        answers.update(zip(calls, found, strict=True))
        return [answer.cut_off for answer in found]

    async def printed_text() -> PrintedText:
        return await verify.read_printed(data, plan) if doc.schema_fields else PrintedText()

    calls, printed = await _both(in_rounds(doc, plan, read), printed_text())
    return await asyncio.to_thread(
        finish, doc, plan, [(call, answers[call]) for call in calls], printed
    )


async def _both[A, B](one: Coroutine[Any, Any, A], other: Coroutine[Any, Any, B]) -> tuple[A, B]:
    first, second = await _together([one, other])
    return first, second


async def _together(work: list[Coroutine[Any, Any, Any]]) -> list[Any]:
    """Run ``work`` at the same time; the first failure cancels the rest and is raised as it is."""
    tasks = [asyncio.ensure_future(one) for one in work]
    try:
        return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
