"""A reviewer's corrections, held to the template of the document they correct, and what the
workflow's rules say of the corrected values."""

import math
from contextlib import suppress
from datetime import date, datetime
from decimal import Decimal
from typing import Any, cast

from repody_common.document_templates import SchemaField, is_empty, scalar_type
from repody_core.app.document_rules import check_rules
from repody_core.domain.errors import InvalidCorrectionError
from repody_core.schemas.pipelines import (
    IdpDocumentsStage,
    PipelineRunResponse,
    PublishedWorkflowStage,
    document_names,
)
from repody_rules import Document, RuleResult
from repody_rules.schema import NUMBER_TYPES, TEMPORAL_TYPES
from repody_rules.values import Missing, Reader, literal, locale_name

ExtractionStage = IdpDocumentsStage | PublishedWorkflowStage
_READ = "extracted_data"


def reviewed_stage(run: PipelineRunResponse | None, position: int) -> ExtractionStage | None:
    """The extraction whose values a review at ``position`` shows: the last one before it."""
    stages = run.stages[: position + 1] if run else []
    return next((stage for stage in reversed(stages) if isinstance(stage, ExtractionStage)), None)


def read_correction(stage: ExtractionStage, field_path: str, value: Any) -> Any:
    """``value`` as the extraction would have stored it in the field ``field_path`` names.

    Raises ``InvalidCorrectionError`` when the template has no such field or the value is not of
    its type. An empty value clears a field. A path outside the extracted values is not typed.
    """
    parts = field_path.split(".")
    if parts[0] != _READ:
        return value
    templates = {
        name: entry.template
        for name, entry in zip(document_names(stage), stage.documents, strict=True)
    }
    template = templates.get(parts[1]) if len(parts) > 2 else None
    if template is None:
        raise InvalidCorrectionError(field_path)
    found = _find(template.schema_fields, parts[2:], top=True)
    if found is None:
        raise InvalidCorrectionError(field_path)
    field, kind = found
    reader = Reader(locale=locale_name(stage.locale) if stage.locale else None)
    try:
        return _typed(field, kind, value, reader)
    except (ValueError, Missing) as exc:
        raise InvalidCorrectionError(field_path, expected=kind) from exc


def recheck(
    stage: ExtractionStage, payload: dict[str, Any], *, received_at: datetime
) -> list[RuleResult]:
    """Every rule of the workflow on the values under review, at the date of the first check."""
    extracted = payload.get(_READ)
    if not stage.rules or not isinstance(extracted, dict):
        return []
    read = cast(dict[str, Any], extracted)
    documents = [
        Document(
            id=entry.artifact_id,
            document_type=entry.template.document_type,
            data=read.get(name) or {},
        )
        for name, entry in zip(document_names(stage), stage.documents, strict=True)
    ]
    return check_rules(stage, documents, received_at=received_at)


def _find(
    fields: list[SchemaField], parts: list[str], *, top: bool = False
) -> tuple[SchemaField, str] | None:
    """The field ``parts`` lead to and the type of the value there (one item of a list, one row of
    a table). The extraction stores a group's fields under dotted keys (``top``), so the group
    itself is not a value there; inside a table's row it is."""
    for width in range(1, len(parts) + 1):
        name = ".".join(parts[:width])
        field = next((f for f in fields if f.name == name), None)
        if field is None:
            continue
        rest, kind = parts[width:], field.template_type
        if kind == "object" and field.children:
            if rest:
                return _find(field.children, rest, top=top)
            return None if top else (field, kind)
        if not rest:
            return field, kind
        if not (rest[0].isascii() and rest[0].isdecimal()):
            return None
        if kind == "object-array":
            return _find(field.children, rest[1:]) if len(rest) > 1 else (field, "object")
        item = "enum" if kind == "multi-enum" else scalar_type(kind)
        return (field, item) if item != kind and len(rest) == 1 else None
    return None


def _typed(field: SchemaField, kind: str, value: Any, reader: Reader) -> Any:
    if isinstance(value, str):
        value = value.strip()
    if is_empty(value):
        return None
    if kind == "object":
        return _row(field.children, value, reader)
    if kind == "object-array":
        return [_row(field.children, row, reader) for row in _items(value)]
    if kind == "multi-enum":
        return [_typed(field, "enum", item, reader) for item in _items(value)]
    if (item := scalar_type(kind)) != kind:
        return [_typed(field, item, part, reader) for part in _items(value)]
    if kind == "enum":
        if value not in field.enum_values:
            raise ValueError("not one of the choices")
        return value
    if kind in NUMBER_TYPES:
        return _number(value, kind, reader)
    if kind in TEMPORAL_TYPES or kind == "boolean":
        return _moment_or_flag(value, kind, reader)
    if not isinstance(value, str):
        raise ValueError("not a text")
    return value


def _items(value: Any) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError("not a list")
    return cast(list[Any], value)


def _row(children: list[SchemaField], row: Any, reader: Reader) -> dict[str, Any]:
    by_name = {child.name: child for child in children}
    if not isinstance(row, dict) or not cast(dict[str, Any], row).keys() <= by_name.keys():
        raise ValueError("not a row of the table")
    return {
        name: _typed(by_name[name], by_name[name].template_type, cell, reader)
        for name, cell in cast(dict[str, Any], row).items()
    }


def _number(value: Any, kind: str, reader: Reader) -> int | float:
    if isinstance(value, str):
        value = _from_text(value, kind, reader)
    if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
        raise ValueError("not a number")
    if not math.isfinite(value):
        raise ValueError("not a finite number")
    if value == int(value):
        return int(value)
    if kind == "integer":
        raise ValueError("not a whole number")
    return float(value)


def _moment_or_flag(value: Any, kind: str, reader: Reader) -> Any:
    if kind == "boolean" and isinstance(value, bool):
        return value
    if not isinstance(value, str):
        raise ValueError(f"not a {kind}")
    found = _from_text(value, kind, reader)
    return found.isoformat() if isinstance(found, date) else value if kind == "time" else found


def _from_text(text: str, kind: str, reader: Reader) -> Any:
    """What a person typed: as a rule's author writes it (``1234.50``, ``2026-12-31``), or as the
    workflow's country does (``1 234,50``, ``31/12/2026``). One that reads differently in the two
    (``1.235`` in Germany) is refused rather than guessed."""
    found: list[Any] = []
    if reader.locale:
        with suppress(Missing):
            found.append(reader.read(text, kind, kind))
    with suppress(ValueError):
        found.append(literal(text, kind))
    if not found or found[0] != found[-1]:
        raise ValueError(f"not one {kind}")
    return found[0]
