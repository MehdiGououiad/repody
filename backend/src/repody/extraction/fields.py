"""Legacy backend shim delegating field extraction helpers to ``repody_idp.extraction.fields``."""

from collections.abc import Iterator
from typing import Any, cast

from repody_idp.extraction import fields as _idp_fields
from repody_idp.extraction.fields import (
    FieldValue as FieldValue,
)
from repody_idp.extraction.fields import (
    disagreements as disagreements,
)
from repody_idp.extraction.fields import (
    parse_answer as parse_answer,
)

from repody.schemas.workflow import SchemaField


def leaves(
    fields: list[SchemaField], data: Any = None, prefix: str = ""
) -> Iterator[tuple[str, SchemaField, Any]]:
    return cast(
        Iterator[tuple[str, SchemaField, Any]],
        _idp_fields.leaves(fields, data, prefix),  # pyright: ignore[reportArgumentType]
    )


def leaf_values(fields: list[SchemaField], data: dict[str, Any]) -> list[FieldValue]:
    return _idp_fields.leaf_values(fields, data)  # pyright: ignore[reportArgumentType]
