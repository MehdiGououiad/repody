"""NuExtract3 requests as OpenAI ``chat.completions.create`` arguments."""

import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from threading import Event
from typing import Any, get_args

from repody_common.document_templates import (
    DocumentDef,
    DocumentKind,
    ExpectedKind,
    SchemaField,
    scalar_type,
)
from repody_idp.extraction import render

TEMPERATURE = 0.2
TOKENS_PER_FIELD = 256
KIND = "document_kind"
PAGE_NUMBER = "invoice_number"
PAGE_ROLE = "page_role"
FIRST_PAGE = "first page of an invoice"
KINDS: dict[str, DocumentKind] = {
    kind.replace("_", " "): kind for kind in (*get_args(ExpectedKind), "other")
}
# One workflow reads all three, and a receipt can be headed "Facture".
BILLS = frozenset({"invoice", "credit_note", "receipt"})
_LOCALE_SENSITIVE_TYPES = frozenset({"date", "date-time", "number", "integer"})
_MDY_REGIONS = frozenset({"US", "AS", "FM", "GU", "MH", "MP", "PH", "PR", "UM", "VI"})
_YMD_REGIONS = frozenset({"CN", "JP", "KR", "TW", "HK", "HU", "LT", "MN", "SE"})
_YMD_LANGS = frozenset({"zh", "ja", "ko", "hu", "lt"})


def page_parts(
    data: bytes,
    mime: str,
    *,
    pages: Sequence[int],
    turns: Mapping[int, int] | None = None,
    stopped: Event | None = None,
) -> list[dict[str, Any]]:
    """``pages`` (from 0) as PNG ``image_url`` parts; refuses a set over the request limit."""
    parts: list[dict[str, Any]] = []
    remaining = render.MAX_ENCODED_BYTES
    for image in render.page_images(data, mime, pages, turns=turns, stopped=stopped):
        with image:
            part = render.image_part(image, remaining=remaining)
        remaining -= len(part["image_url"]["url"])
        parts.append(part)
    return parts


def template_node(field: SchemaField) -> Any:
    """The NuExtract template value for one field (recursive for objects)."""
    match field.template_type:
        case "object":
            return template(field.children)
        case "object-array":
            return [template(field.children)]
        case "enum":
            return field.enum_values
        case "multi-enum":
            return [field.enum_values]
        case kind if scalar_type(kind) != kind:
            return [scalar_type(kind)]
        case kind:
            return kind


def template(fields: list[SchemaField]) -> dict[str, Any]:
    return {field.name: template_node(field) for field in fields if field.name}


def asking_kind(doc: DocumentDef) -> DocumentDef:
    """``doc`` with one more field, the kind of the document, when its template expects one.

    The model picks from every kind and is not told which is expected: asked whether a file is a
    payslip or not, it says yes to most bank statements.
    """
    if not doc.expected_kind or not doc.schema_fields or KIND in template(doc.schema_fields):
        return doc
    question = SchemaField(
        name=KIND,
        template_type="enum",
        enum_values=[*KINDS],
        description="What kind of document this is",
    )
    return doc.model_copy(update={"schema_fields": [*doc.schema_fields, question]})


def is_credit_note(answer: Any) -> bool:
    """Whether the model says the document is a credit note."""
    return answer == "credit note"


def other_kind(doc: DocumentDef, answer: Any) -> DocumentKind | None:
    """What the model says the document is, when that is not what its template expects."""
    if isinstance(answer, list):
        answer = answer[0] if len(answer) == 1 else None
    found = KINDS.get(answer) if isinstance(answer, str) else None
    if found is None or found == doc.expected_kind or {found, doc.expected_kind} <= BILLS:
        return None
    return found


def asking_page(doc: DocumentDef) -> DocumentDef:
    """The question about one page of a bill: which invoice it is, and whether one starts there.

    Asked about every page at once, the model gives the first invoice and stops, or gives its
    number to every page. The template's own notes are about other fields, so they stay out.
    """
    questions = [
        SchemaField(
            name=PAGE_NUMBER,
            template_type="verbatim-string",
            description="The number of the invoice this page belongs to, as printed on the page",
        ),
        SchemaField(
            name=PAGE_ROLE,
            template_type="enum",
            enum_values=[FIRST_PAGE, "next page of an invoice", "not an invoice"],
            description="What this page is",
        ),
    ]
    return DocumentDef(id=doc.id, expected_kind=doc.expected_kind, schema=questions)


def page_invoice(answer: dict[str, Any]) -> tuple[str, bool]:
    """The number of the invoice a page belongs to (empty when unread), and whether it starts it."""
    number = answer.get(PAGE_NUMBER)
    number = "".join(number.split()).casefold() if isinstance(number, str) else ""
    return number, answer.get(PAGE_ROLE) == FIRST_PAGE


def count_invoices(pages: Iterable[tuple[str, bool]]) -> int:
    """How many invoices the pages hold. One whose number cannot be read counts by its first page,
    and a second copy of an invoice does not count."""
    seen: set[str] = set()
    starts = 0
    for number, first in pages:
        starts += first and number not in seen
        if number:
            seen.add(number)
    return max(len(seen), starts)


def invoice_starts(pages: Sequence[tuple[str, bool]]) -> list[int]:
    """The page (from 1) each of several invoices starts on, when every page is clear about it.

    Empty when there is one invoice, or any doubt: a first page without a new number, a new number
    on another page, or the pages of one invoice on both sides of another.
    """
    starts: list[int] = []
    seen: list[str] = []
    for page, (number, first) in enumerate(pages, 1):
        new = bool(number) and number not in seen
        if new is not first or (number and not new and number != seen[-1]):
            return []
        if new:
            seen.append(number)
            starts.append(page)
    # Pages before the first invoice, such as a letter, belong to no invoice.
    return starts if len(starts) > 1 and starts[0] == 1 else []


def _field_notes(fields: list[SchemaField], prefix: str = "") -> Iterator[str]:
    for field in fields:
        if not field.name:
            continue
        path = f"{prefix}{field.name}"
        if field.description:
            yield f"- {path}: {field.description}"
        yield from _field_notes(field.children, f"{path}.")


def _has_locale_sensitive_fields(fields: list[SchemaField]) -> bool:
    return any(
        scalar_type(field.template_type) in _LOCALE_SENSITIVE_TYPES
        or _has_locale_sensitive_fields(field.children)
        for field in fields
    )


def _date_order_for_locale(locale: str) -> str:
    """CLDR short-date ordering for a BCP-47 tag (``fr-MA`` -> ``DD/MM/YYYY``, ``en-US`` -> ``MM/DD/YYYY``)."""
    parts = [part for part in locale.strip().replace("_", "-").split("-") if part]
    if not parts:
        return "DD/MM/YYYY"
    lang = parts[0].lower()
    region = next((p.upper() for p in parts[1:] if len(p) == 2 and p.isalpha()), "")
    if region in _MDY_REGIONS:
        return "MM/DD/YYYY"
    if region in _YMD_REGIONS or (not region and lang in _YMD_LANGS):
        return "YYYY-MM-DD"
    return "DD/MM/YYYY"


def _locale_hint(doc: DocumentDef, locale: str | None) -> str:
    tag = (locale or "").strip()
    if not tag or not _has_locale_sensitive_fields(doc.schema_fields):
        return ""
    order = _date_order_for_locale(tag)
    return (
        f"Document locale: {tag}. Interpret ambiguous numeric dates as {order} "
        f"(output ISO YYYY-MM-DD) and follow {tag} number separators."
    )


def instructions(doc: DocumentDef, *, locale: str | None = None) -> str:
    """Free-text instructions: optional locale hint, document notes, then field descriptions."""
    notes = list(_field_notes(doc.schema_fields))
    blocks = [
        _locale_hint(doc, locale),
        doc.extraction_instructions.strip(),
        "\n".join(["Field guidance:", *notes]) if notes else "",
    ]
    return "\n\n".join(block for block in blocks if block)


def _has_list(fields: list[SchemaField]) -> bool:
    return any(
        field.template_type in ("object-array", "multi-enum")
        or scalar_type(field.template_type) != field.template_type
        or _has_list(field.children)
        for field in fields
    )


def _leaves(fields: list[SchemaField]) -> int:
    return sum(_leaves(field.children) if field.children else 1 for field in fields)


def answer_budget(doc: DocumentDef, max_tokens: int) -> int:
    """Bound the answer length for list-free schemas while keeping full budget for tables/lists."""
    if _has_list(doc.schema_fields):
        return max_tokens
    return min(max_tokens, TOKENS_PER_FIELD * (1 + _leaves(doc.schema_fields)))


def structured_request(
    doc: DocumentDef, model: str, *, max_tokens: int, locale: str | None = None
) -> dict[str, Any]:
    """Request body; the page images go in the last (user) message."""
    examples = [ex for ex in doc.extraction_icl_examples if ex.input.strip() and ex.output.strip()]
    kwargs: dict[str, Any] = {
        "template": json.dumps(template(doc.schema_fields), indent=4),
        "enable_thinking": False,
    }
    if text := instructions(doc, locale=locale):
        kwargs["instructions"] = text
    return {
        "model": model,
        "temperature": TEMPERATURE,
        "max_tokens": answer_budget(doc, max_tokens),
        "messages": [
            *(
                {
                    "role": "developer",
                    "content": [
                        {"type": "text", "text": ex.input.strip()},
                        {"type": "text", "text": ex.output.strip()},
                    ],
                }
                for ex in examples
            ),
            {"role": "user", "content": []},
        ],
        "extra_body": {"chat_template_kwargs": kwargs},
    }


def markdown_request(model: str, *, max_tokens: int) -> dict[str, Any]:
    return {
        "model": model,
        "temperature": TEMPERATURE,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": []}],
        "extra_body": {"chat_template_kwargs": {"mode": "markdown", "enable_thinking": False}},
    }
