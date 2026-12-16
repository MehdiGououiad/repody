"""NuExtract3 requests as OpenAI ``chat.completions.create`` arguments."""

import json
from collections.abc import Iterator, Mapping, Sequence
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
PAGES = "page_numbers"
KINDS: dict[str, DocumentKind] = {
    kind.replace("_", " "): kind for kind in (*get_args(ExpectedKind), "other")
}
# One workflow reads all three, and a receipt can be headed "Facture".
_BILLS = frozenset({"invoice", "credit_note", "receipt"})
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


def other_kind(doc: DocumentDef, answer: Any) -> DocumentKind | None:
    """What the model says the document is, when that is not what its template expects."""
    if isinstance(answer, list):
        answer = answer[0] if len(answer) == 1 else None
    found = KINDS.get(answer) if isinstance(answer, str) else None
    if found is None or found == doc.expected_kind or {found, doc.expected_kind} <= _BILLS:
        return None
    return found


def asking_pages(doc: DocumentDef, pages: int) -> DocumentDef:
    """``doc`` with one more table, the invoice each page belongs to, when there are several pages.

    Asked for the invoice numbers of the file, the model gives a list only now and then. Asked page
    by page, it repeats the number of a long invoice on every page, and gives each one of a bundle.
    """
    if pages < 2 or doc.expected_kind not in _BILLS or not doc.schema_fields:
        return doc
    if PAGES in template(doc.schema_fields):
        return doc
    question = SchemaField(
        name=PAGES,
        template_type="object-array",
        description="One row per page of the file",
        children=[
            SchemaField(name="page", template_type="integer", description="The page, from 1"),
            SchemaField(
                name="invoice_number",
                template_type="verbatim-string",
                description="The number of the invoice this page belongs to, as printed on the page",
            ),
        ],
    )
    return doc.model_copy(update={"schema_fields": [*doc.schema_fields, question]})


def invoice_count(answer: Any) -> int | None:
    """How many invoices the pages belong to, when it is more than one."""
    rows = answer if isinstance(answer, list) else []
    numbers = {
        "".join(number.split()).casefold()
        for row in rows
        if isinstance(row, dict) and isinstance(number := row.get("invoice_number"), str)
    } - {""}
    return len(numbers) if len(numbers) > 1 else None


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
