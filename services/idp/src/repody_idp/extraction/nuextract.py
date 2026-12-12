"""NuExtract3 requests as OpenAI ``chat.completions.create`` arguments."""

import json
from collections.abc import Iterator
from threading import Event
from typing import Any

from repody_common.document_templates import DocumentDef, SchemaField, scalar_type
from repody_idp.extraction import render

TEMPERATURE = 0.2
TOKENS_PER_FIELD = 256


def page_parts(
    data: bytes, mime: str, *, max_pages: int, area: float = 1.0, stopped: Event | None = None
) -> tuple[list[dict[str, Any]], int]:
    """Render PDF pages or a single image to PNG ``image_url`` parts."""
    if mime == render.PDF:
        return render.pdf_page_parts(data, max_pages=max_pages, area=area, stopped=stopped)
    with render.open_image(data) as img:
        resized = render.model_image(img, area)
        try:
            return [render.image_part(resized)], 1
        finally:
            if resized is not img:
                resized.close()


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


def _field_notes(fields: list[SchemaField], prefix: str = "") -> Iterator[str]:
    for field in fields:
        if not field.name:
            continue
        path = f"{prefix}{field.name}"
        if field.description:
            yield f"- {path}: {field.description}"
        yield from _field_notes(field.children, f"{path}.")


def instructions(doc: DocumentDef) -> str:
    """Free-text instructions: the document's notes, then each field's description."""
    notes = list(_field_notes(doc.schema_fields))
    blocks = [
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


def structured_request(doc: DocumentDef, model: str, *, max_tokens: int) -> dict[str, Any]:
    """Request body; the page images go in the last (user) message."""
    examples = [ex for ex in doc.extraction_icl_examples if ex.input.strip() and ex.output.strip()]
    kwargs: dict[str, Any] = {
        "template": json.dumps(template(doc.schema_fields), indent=4),
        "enable_thinking": False,
    }
    if text := instructions(doc):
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
