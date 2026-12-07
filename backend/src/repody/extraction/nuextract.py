"""Legacy backend shim delegating NuExtract request shaping to ``repody_idp.extraction.nuextract``."""

from typing import Any

from repody_idp.extraction import nuextract as _idp_nuextract
from repody_idp.extraction.nuextract import (
    TEMPERATURE as TEMPERATURE,
)
from repody_idp.extraction.nuextract import (
    TOKENS_PER_FIELD as TOKENS_PER_FIELD,
)
from repody_idp.extraction.nuextract import (
    markdown_request as markdown_request,
)
from repody_idp.extraction.nuextract import (
    page_parts as page_parts,
)

from repody.schemas.workflow import DocumentDef, SchemaField


def template_node(field: SchemaField) -> Any:
    return _idp_nuextract.template_node(field)  # pyright: ignore[reportArgumentType]


def template(fields: list[SchemaField]) -> dict[str, Any]:
    return _idp_nuextract.template(fields)  # pyright: ignore[reportArgumentType]


def instructions(doc: DocumentDef) -> str:
    return _idp_nuextract.instructions(doc)  # pyright: ignore[reportArgumentType]


def answer_budget(doc: DocumentDef, max_tokens: int) -> int:
    return _idp_nuextract.answer_budget(doc, max_tokens)  # pyright: ignore[reportArgumentType]


def structured_request(doc: DocumentDef, model: str, *, max_tokens: int) -> dict[str, Any]:
    return _idp_nuextract.structured_request(
        doc,  # pyright: ignore[reportArgumentType]
        model,
        max_tokens=max_tokens,
    )
