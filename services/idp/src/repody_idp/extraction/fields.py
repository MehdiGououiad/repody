"""NuExtract's JSON answer as one value per schema leaf, for the report and rules.

``object`` fields expand to ``parent.child`` keys; an ``object-array`` stays one leaf whose
value is its list of rows. Values keep the JSON type the model returned; a field the model
left out (or returned empty) is None.
"""

from collections.abc import Iterator
from typing import Any

import json_repair

from repody_common.document_templates import SchemaField, is_empty, scalar_type


def leaves(
    fields: list[SchemaField], data: Any = None, prefix: str = ""
) -> Iterator[tuple[str, SchemaField, Any]]:
    """``(key, field, value in data)`` for every leaf of the schema."""
    for field in fields:
        if not field.name:
            continue
        key = f"{prefix}{field.name}"
        value = data.get(field.name) if isinstance(data, dict) else None
        if field.template_type == "object" and field.children:
            yield from leaves(field.children, value, f"{key}.")
        else:
            yield key, field, value


def cells(field: SchemaField, value: Any, key: str) -> Iterator[tuple[str, str, Any]]:
    """``(key, scalar type, value)`` for each value inside one leaf: ``lines[0].total``."""
    match value:
        case None:
            return
        case list() if field.children:
            for index, row in enumerate(value):
                yield from _row_cells(field, row, f"{key}[{index}]")
        case dict():
            yield from _row_cells(field, value, key)
        case list():
            for index, item in enumerate(value):
                yield f"{key}[{index}]", scalar_type(field.template_type), item
        case _:
            yield key, scalar_type(field.template_type), value


def _row_cells(field: SchemaField, row: Any, key: str) -> Iterator[tuple[str, str, Any]]:
    if isinstance(row, dict):
        for child in field.children:
            yield from cells(child, row.get(child.name), f"{key}.{child.name}")


def parse_answer(answer: str | None) -> tuple[dict[str, Any], str | None]:
    """The model's JSON object, repaired when slightly malformed, or ``({}, why)``."""
    if not answer:
        return {}, "The model returned no answer."
    data = json_repair.loads(answer)
    if not isinstance(data, dict):
        return {}, "The model's answer is not a JSON object."
    return data, None


def leaf_values(fields: list[SchemaField], data: dict[str, Any]) -> dict[str, Any]:
    """Every leaf's key with its value in the model's answer."""
    return {key: _clean(_shaped(value, field)) for key, field, value in leaves(fields, data)}


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        value = value.strip()
    return None if is_empty(value) else value


def _shaped(value: Any, field: SchemaField) -> Any:
    """The value in its field's shape (unwraps single-item list enums, shapes nested rows)."""
    match field.template_type:
        case "enum" if isinstance(value, list) and len(value) == 1 and isinstance(value[0], str):
            return value[0]
        case "object-array" if isinstance(value, list):
            return [_row(row, field.children) for row in value]
        case "object" if isinstance(value, dict):
            return _row(value, field.children)
        case _:
            return value


def _row(row: Any, children: list[SchemaField]) -> Any:
    if not isinstance(row, dict):
        return row
    by_name = {child.name: child for child in children}
    return {k: _shaped(v, by_name[k]) if k in by_name else v for k, v in row.items()}
