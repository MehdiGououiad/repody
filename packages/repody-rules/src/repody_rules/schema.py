"""What a definition's schemas declare, as rules address it.

A rule names a field ``total`` (when one of its documents has it) or ``invoice.total``; names
are compared by ``field_key``. Types are NuExtract template types.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass, field

from repody_rules.model import (
    MAX_AST_DEPTH,
    MAX_SCHEMA_DEPTH,
    Abs,
    Agg,
    Aggregate,
    All,
    AnyOf,
    Arithmetic,
    Calc,
    Column,
    Condition,
    DateDiff,
    DateShift,
    Definition,
    FieldRef,
    ForEachRow,
    LiteralValue,
    Operator,
    Predicate,
    Round,
    Rule,
    SchemaField,
    TextEquals,
    Today,
    Value,
    Within,
)

NUMBER = "number"
NUMBER_TYPES = frozenset({"number", "integer"})
TEMPORAL_TYPES = frozenset({"date", "date-time", "time"})
TABLE_TYPE = "object-array"
LIST_SUFFIX = "-list"

_SPACES = re.compile(r"\s+")


def field_key(name: str) -> str:
    """Canonical name of a field: ``Total  Amount`` -> ``total_amount``, ``a.b`` -> ``a__b``
    (the builder's ``lib/rules/field-key.ts`` matches it)."""
    return _SPACES.sub("_", name.strip().lower()).replace(".", "__")


def is_list_type(template_type: str) -> bool:
    return template_type == "multi-enum" or (
        template_type.endswith(LIST_SUFFIX) and template_type != LIST_SUFFIX
    )


def is_collection(template_type: str) -> bool:
    """A list (``<type>-list``, ``multi-enum``) or a table (``object-array``)."""
    return template_type == TABLE_TYPE or is_list_type(template_type)


def operators_for(template_type: str) -> list[Operator]:
    """Every type takes presence checks; lists and tables only those; numbers and dates are
    also ordered."""
    presence: list[Operator] = ["EXISTS", "IS_EMPTY"]
    if is_list_type(template_type) or template_type in (TABLE_TYPE, "object"):
        return presence
    ordered: list[Operator] = [">", ">=", "<", "<="]
    equality: list[Operator] = ["==", "!=", "IN", "NOT_IN"]
    return [
        *equality,
        *(ordered if template_type in NUMBER_TYPES | TEMPORAL_TYPES else ()),
        *presence,
    ]


@dataclass(frozen=True, slots=True)
class Leaf:
    """A field a rule can read: its path in the document's JSON, its type, and (for a table)
    its columns by ``field_key``: (name, type)."""

    document_type: str  # field_key of the document type
    path: tuple[str, ...]
    template_type: str
    columns: dict[str, tuple[str, str]] = field(default_factory=dict[str, tuple[str, str]])


class UnresolvedError(LookupError):
    """A name no document has, or (``ambiguous``) more than one has."""

    def __init__(self, name: str, *, ambiguous: bool = False) -> None:
        super().__init__(name)
        self.name, self.ambiguous = name, ambiguous


def _leaves(
    fields: list[SchemaField], path: tuple[str, ...] = (), depth: int = 1
) -> Iterator[tuple[tuple[str, ...], SchemaField]]:
    for f in fields:
        if not f.name:
            continue
        if f.template_type == "object" and f.children:
            if depth < MAX_SCHEMA_DEPTH:
                yield from _leaves(f.children, (*path, f.name), depth + 1)
        else:
            yield (*path, f.name), f


def schema_exceeds_depth(fields: list[SchemaField], depth: int = 1) -> bool:
    """Whether any nested object schema exceeds ``MAX_SCHEMA_DEPTH``."""
    for f in fields:
        if f.children and (
            depth >= MAX_SCHEMA_DEPTH or schema_exceeds_depth(f.children, depth + 1)
        ):
            return True
    return False


@dataclass(frozen=True, slots=True)
class Schema:
    """Leaves by document type (``field_key``) then by the leaf's ``field_key``."""

    documents: dict[str, dict[str, Leaf]]
    ids: dict[str, str]  # document definition id -> field_key of its type

    @classmethod
    def of(cls, definition: Definition) -> "Schema":
        documents: dict[str, dict[str, Leaf]] = {}
        for doc in definition.documents:
            doc_key = field_key(doc.document_type)
            leaves = documents.setdefault(doc_key, {})
            for path, f in _leaves(doc.schema_fields):
                columns = {field_key(c.name): (c.name, c.template_type) for c in f.children}
                leaves.setdefault(
                    field_key(".".join(path)), Leaf(doc_key, path, f.template_type, columns)
                )
        return cls(
            documents, {doc.id: field_key(doc.document_type) for doc in definition.documents}
        )

    def allowed(self, rule: Rule) -> list[str]:
        """The document types a rule reads: those it applies to, or every one."""
        chosen = [self.ids[d] for d in rule.applies_to if d in self.ids]
        return list(dict.fromkeys(chosen)) or list(self.documents)

    def resolve(self, name: str, allowed: list[str]) -> Leaf:
        key = field_key(name)
        for doc in allowed:
            if key.startswith(f"{doc}__") and (
                leaf := self.documents[doc].get(key[len(doc) + 2 :])
            ):
                return leaf
        found = [leaves[key] for doc in allowed if key in (leaves := self.documents[doc])]
        if len(found) != 1:
            raise UnresolvedError(name, ambiguous=len(found) > 1)
        return found[0]


@dataclass(frozen=True, slots=True)
class Scope:
    """Where a node is read: the rule's documents and, inside a row check, the table's leaf."""

    schema: Schema
    allowed: list[str]
    table: Leaf | None = None

    def column(self, name: str) -> tuple[str, str] | None:
        return self.table.columns.get(field_key(name)) if self.table else None


def static_type(node: Value, scope: Scope, depth: int = 0) -> str | None:
    """The type a value has before it is read; None for a literal (it takes the other side's)
    or a name that does not resolve. Raises nothing."""
    if depth > MAX_AST_DEPTH:
        return None
    match node:
        case FieldRef(field=name):
            try:
                return scope.schema.resolve(name, scope.allowed).template_type
            except UnresolvedError:
                return None
        case Column(column=name):
            found = scope.column(name)
            return found[1] if found else None
        case Today():
            return "date"
        case DateShift(value=inner):
            return static_type(inner, scope, depth + 1) or "date"
        case LiteralValue():
            return None
        case Arithmetic() | Aggregate() | Calc() | Abs() | Round() | Agg() | DateDiff():
            return NUMBER


def field_names(node: Value | Predicate | None, depth: int = 0) -> Iterator[str]:
    """Every field name a value or predicate reads, in order (a table counts as one)."""
    if depth > MAX_AST_DEPTH:
        return
    match node:
        case FieldRef(field=name) | Aggregate(table=name):
            if name.strip():
                yield name
        case Agg(table=name, where=inner) | ForEachRow(table=name, predicate=inner):
            if name.strip():
                yield name
            yield from field_names(inner, depth + 1)
        case Calc(args=items) | All(predicates=items) | AnyOf(predicates=items):
            for item in items:
                yield from field_names(item, depth + 1)
        case Abs(value=inner) | Round(value=inner) | DateShift(value=inner):
            yield from field_names(inner, depth + 1)
        case (
            Arithmetic(left=a, right=b)
            | DateDiff(start=a, end=b)
            | Condition(left=a, right=b)
            | TextEquals(left=a, right=b)
            | Within(left=a, right=b)
        ):
            yield from field_names(a, depth + 1)
            yield from field_names(b, depth + 1)
        case _:  # a literal, today, a column or nothing: no field
            return
