"""NuExtract template type taxonomy and allowed rule operators per type.

Single source of truth for the workflow builder (`lib/api/catalog.json`) and Core's
`GET /v1/catalog` endpoint.
"""

from typing import Literal

from pydantic import Field

from repody_rules.model import Model, Operator
from repody_rules.schema import (
    LIST_SUFFIX,
    NUMBER_TYPES,
    TABLE_TYPE,
    TEMPORAL_TYPES,
    operators_for,
)

TypeGroup = Literal["common", "structure", "advanced"]

LEAF_TYPES: dict[str, TypeGroup] = {
    "verbatim-string": "common",
    "string": "common",
    "integer": "common",
    "number": "common",
    "date": "common",
    "time": "common",
    "date-time": "common",
    "boolean": "common",
    "currency": "common",
    "email-address": "common",
    "phone-number": "common",
    "duration": "advanced",
    "country": "advanced",
    "language": "advanced",
    "language-tag": "advanced",
    "script": "advanced",
    "url": "advanced",
    "iban": "advanced",
    "bic": "advanced",
    "unit-code": "advanced",
}
STRUCTURE_TYPES = ("object", "object-array", "enum", "multi-enum")
DEFAULT_TYPE = "verbatim-string"
ORDERED_TYPES = NUMBER_TYPES | TEMPORAL_TYPES
PRESENCE_OPERATORS: tuple[Operator, ...] = ("EXISTS", "IS_EMPTY")


class TemplateTypeInfo(Model):
    value: str
    group: TypeGroup
    listable: bool


class Catalog(Model):
    """Field types and rule operators offered by the workflow builder."""

    template_types: list[TemplateTypeInfo]
    default_type: str
    number_types: list[str]
    ordered_types: list[str]
    table_type: str
    operators_by_type: dict[str, list[Operator]] = Field(
        description="Operators each type takes (lists as `<type>-list`); other types: the default's."
    )
    presence_operators: list[Operator] = Field(description="Operators with no right-hand side.")


def catalog() -> Catalog:
    return Catalog(
        template_types=[
            *(TemplateTypeInfo(value=t, group=g, listable=True) for t, g in LEAF_TYPES.items()),
            *(
                TemplateTypeInfo(value=t, group="structure", listable=False)
                for t in STRUCTURE_TYPES
            ),
        ],
        default_type=DEFAULT_TYPE,
        number_types=sorted(NUMBER_TYPES),
        ordered_types=sorted(ORDERED_TYPES),
        table_type=TABLE_TYPE,
        operators_by_type={
            t: operators_for(t)
            for t in [
                *LEAF_TYPES,
                *(f"{leaf}{LIST_SUFFIX}" for leaf in LEAF_TYPES),
                *STRUCTURE_TYPES,
            ]
        },
        presence_operators=list(PRESENCE_OPERATORS),
    )
