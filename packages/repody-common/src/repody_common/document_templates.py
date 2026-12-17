"""Document schemas shared by Core workflow definitions and IDP extraction."""

from __future__ import annotations

import re
from collections import Counter
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, Field, StringConstraints, model_validator

from repody_common.models import CamelModel, Id, Name, Text

TypeGroup = Literal["common", "structure", "advanced"]

ExpectedKind = Literal[
    "invoice",
    "credit_note",
    "receipt",
    "quote",
    "purchase_order",
    "delivery_note",
    "payslip",
    "bank_statement",
    "identity_document",
    "contract",
]
DocumentKind = ExpectedKind | Literal["other"]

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
LIST_SUFFIX = "-list"  # platform spelling of a NuExtract list: `number-list` is `["number"]`
# Parameterised NuExtract types such as `region:FR`.
_PARAMETERISED = re.compile(r"^[a-z][a-z-]*:[A-Za-z0-9_-]+$")


_SPACES = re.compile(r"\s+")


def field_key(name: str) -> str:
    """Canonical name of a field: ``Total  Amount`` -> ``total_amount``, ``a.b`` -> ``a__b``.

    Rules address fields by it, and two fields of one schema level may not share it. The
    builder matches field names with the same rule (``lib/rules/field-key.ts``).
    """
    return _SPACES.sub("_", name.strip().lower()).replace(".", "__")


def scalar_type(template_type: str) -> str:
    """The type without its ``-list`` suffix."""
    if template_type.endswith(LIST_SUFFIX) and template_type != LIST_SUFFIX:
        return template_type.removesuffix(LIST_SUFFIX)
    return template_type


def is_empty(value: object) -> bool:
    """Whether an extracted value counts as missing."""
    return value is None or value in ("", [], {})


def _check_template_type(value: str) -> str:
    value = value.strip() or DEFAULT_TYPE
    scalar = scalar_type(value)
    if value in STRUCTURE_TYPES or scalar in LEAF_TYPES or _PARAMETERISED.match(scalar):
        return value
    raise ValueError(f"Unknown template type {value!r}.")


TemplateType = Annotated[str, AfterValidator(_check_template_type)]


MAX_FIELDS = 300  # per document, at every level together
MAX_DEPTH = 5  # objects within objects
MAX_CHOICES = 100
MAX_EXAMPLES = 5
MAX_EXAMPLE_CHARS = 20_000


class SchemaField(CamelModel):
    """One field of the Repody VLM template.

    ``template_type`` is a leaf type (``verbatim-string``, ``number``, …),
    ``<leaf>-list``, ``enum`` / ``multi-enum`` (with ``enum_values``) or ``object`` /
    ``object-array`` (with ``children``).
    """

    id: Id = ""
    name: Name
    description: Text = ""
    template_type: TemplateType = DEFAULT_TYPE
    enum_values: list[Name] = Field(default_factory=list, max_length=MAX_CHOICES)
    children: list[SchemaField] = Field(default_factory=list, max_length=MAX_FIELDS)
    required: bool = Field(
        default=False,
        description="A document where it is empty needs a review. It has no effect on a group of "
        "fields, or on the columns of a table.",
    )

    @model_validator(mode="after")
    def _choices(self) -> Self:
        if self.template_type in ("enum", "multi-enum") and len(self.enum_values) < 2:
            raise ValueError(f"{self.template_type} field {self.name!r} needs at least 2 choices.")
        return self


class IclExample(CamelModel):
    """An in-context example for Repody VLM: input text and the JSON it should produce."""

    input: Annotated[str, StringConstraints(max_length=MAX_EXAMPLE_CHARS)]
    output: Annotated[str, StringConstraints(max_length=MAX_EXAMPLE_CHARS)]


class DocumentDef(CamelModel):
    id: Id
    document_type: Name = ""
    expected_kind: ExpectedKind | None = Field(
        default=None,
        description="A file of another kind needs a review. Not checked when empty.",
    )
    schema_fields: list[SchemaField] = Field(
        default_factory=list, alias="schema", max_length=MAX_FIELDS
    )
    extraction_instructions: Text = ""
    markdown_extraction: bool = Field(
        default=False, description="Transcribe the document to Markdown when it has no fields."
    )
    extraction_icl_examples: list[IclExample] = Field(default_factory=list, max_length=MAX_EXAMPLES)

    @model_validator(mode="after")
    def _bounded(self) -> Self:
        def walk(fields: list[SchemaField], depth: int, where: str) -> int:
            if fields and depth > MAX_DEPTH:
                raise ValueError(f"Fields nest at most {MAX_DEPTH} levels deep.")
            counts = Counter(field_key(f.name) for f in fields if f.name)
            if dupes := sorted(key for key, count in counts.items() if count > 1):
                raise ValueError(f"{where}: duplicate field name(s) {', '.join(dupes)}.")
            return sum(1 + walk(f.children, depth + 1, f"{where}.{f.name}") for f in fields)

        if walk(self.schema_fields, 1, self.document_type or "Document") > MAX_FIELDS:
            raise ValueError(f"A document has at most {MAX_FIELDS} fields.")
        return self

    @property
    def wants_extraction(self) -> bool:
        return bool(self.schema_fields) or self.markdown_extraction
