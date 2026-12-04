"""The NuExtract template types a schema field can have, and what rules can do with each.

The single source of this taxonomy: the API validates fields with it, the rules engine
compares values by it, and the web app builds with a copy generated next to the OpenAPI
document (``lib/api/catalog.json``, ``bun run codegen:api``); API clients read ``GET /v1/catalog``.
https://huggingface.co/numind/NuExtract3/blob/main/TYPES.md
"""

from pydantic import Field
from repody_common.document_templates import DEFAULT_TYPE as DEFAULT_TYPE
from repody_common.document_templates import LEAF_TYPES, LIST_SUFFIX, STRUCTURE_TYPES, TypeGroup
from repody_common.document_templates import TemplateType as TemplateType
from repody_common.document_templates import field_key as field_key
from repody_common.document_templates import is_empty as is_empty
from repody_common.document_templates import scalar_type as scalar_type

from repody.schemas.common import CamelModel
from repody.schemas.rule import PRESENCE_OPERATORS, Operator


def is_list_type(template_type: str) -> bool:
    """Types whose value is a JSON list of values (not a table): ``<type>-list``, multi-enum."""
    return template_type == "multi-enum" or scalar_type(template_type) != template_type


NUMBER_TYPES = frozenset({"number", "integer"})
TEMPORAL_TYPES = frozenset({"date", "date-time", "time"})  # ISO 8601, compared as dates
ORDERED_TYPES = NUMBER_TYPES | TEMPORAL_TYPES
TABLE_TYPE = "object-array"

EQUALITY_OPERATORS: tuple[Operator, ...] = ("==", "!=", "IN", "NOT_IN")
ORDERING_OPERATORS: tuple[Operator, ...] = (">", ">=", "<", "<=")


def operators_for(template_type: str) -> list[Operator]:
    """The operators a condition can apply to a value of this type: every type takes presence
    checks; lists and tables only those (aggregate a table to compare it); numbers and dates
    are also ordered. Saving a rule checks it (rules.evaluate), and the builder offers these."""
    if is_list_type(template_type) or template_type in (TABLE_TYPE, "object"):
        return list(PRESENCE_OPERATORS)
    ordered = ORDERING_OPERATORS if template_type in ORDERED_TYPES else ()
    return [*EQUALITY_OPERATORS, *ordered, *PRESENCE_OPERATORS]


class TemplateTypeInfo(CamelModel):
    value: str
    group: TypeGroup
    listable: bool


class Catalog(CamelModel):
    """What the builder offers: field types, and which of them rules can order or add."""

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
