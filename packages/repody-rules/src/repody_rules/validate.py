"""What keeps a definition from being saved: rules left incomplete, names no schema has, and
operators or literals that do not fit the types they read.

1.0's conditions get 1.0's messages, the first problem of each condition only.
"""

from collections.abc import Iterator
from typing import Any

from repody_rules.describe import describe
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
    Issue,
    LiteralValue,
    Predicate,
    Round,
    TextEquals,
    Value,
    Within,
)
from repody_rules.schema import (
    NUMBER_TYPES,
    TABLE_TYPE,
    Schema,
    Scope,
    UnresolvedError,
    field_key,
    is_collection,
    operators_for,
    schema_exceeds_depth,
    static_type,
)
from repody_rules.values import (
    Reader,
    id_validator,
    literal,
    locale_name,
    normalise,
    temporal_literal,
    zone,
)

Found = tuple[str, str, str]  # (path, code, message)
DATE_TYPES = frozenset({"date", "date-time"})
_ORDERING_OPERATORS = frozenset({">", ">=", "<", "<="})


def _type_family(kind: str | None) -> str | None:
    if kind is None:
        return None
    if kind in NUMBER_TYPES:
        return "number"
    if kind in DATE_TYPES:
        return "date"
    return kind


def _field(name: str, scope: Scope, path: str) -> Iterator[Found]:
    try:
        scope.schema.resolve(name, scope.allowed)
    except UnresolvedError as exc:
        if exc.ambiguous:
            yield path, "ambiguous_field", f"{name} is in several documents: name the document."
        else:
            yield path, "unknown_field", f"Unknown field {name}: it is not in the document schemas."


def _typed(
    node: Value, wanted: frozenset[str], what: str, scope: Scope, path: str, depth: int = 0
) -> Iterator[Found]:
    """``node`` is valid and of a ``wanted`` type (a literal must read as the first one)."""
    issues = list(_value(node, scope, path, depth))
    yield from issues
    if issues:
        return
    if isinstance(node, LiteralValue):
        try:
            if wanted == DATE_TYPES:
                temporal_literal(node.value)
            else:
                literal(node.value, min(wanted))
        except ValueError:
            yield path, "bad_literal", f"{node.value!r} is not a {what}."
    elif (found := static_type(node, scope)) not in wanted:
        yield path, "type_mismatch", f"{describe(node)} is not a {what}; it is {found}."


def _table(name: str, scope: Scope, path: str) -> Iterator[Found]:
    issues = list(_field(name, scope, path))
    yield from issues
    if not issues and scope.schema.resolve(name, scope.allowed).template_type != TABLE_TYPE:
        yield path, "type_mismatch", f"{name} is not an object-array field."


def _arithmetic(node: Arithmetic, scope: Scope, path: str) -> Iterator[Found]:
    a, b = node.left, node.right
    if not (a.field.strip() and b.field.strip()):
        yield path, "incomplete", "Choose both fields of the arithmetic."
        return
    for ref in (a, b):
        yield from _field(ref.field, scope, path)
    for ref in (a, b):
        if static_type(ref, scope) not in NUMBER_TYPES | {None}:
            message = f"Arithmetic needs number fields; {ref.field} is not a number."
            yield path, "type_mismatch", message


def _aggregate(node: Aggregate, scope: Scope, path: str) -> Iterator[Found]:
    if scope.table is not None:
        yield path, "nested_row_check", "Row aggregates cannot be nested inside another row check."
        return
    if not node.table.strip():
        yield path, "incomplete", "Choose the table field to aggregate."
    elif node.fn != "count_rows_where" and not node.column.strip():
        yield path, "incomplete", "Choose the column to sum."
    else:
        yield from _legacy_aggregate(node, scope, path)


def _agg(node: Agg, scope: Scope, path: str, depth: int = 0) -> Iterator[Found]:
    if scope.table is not None:
        yield path, "nested_row_check", "Row aggregates cannot be nested inside another row check."
        return
    issues = list(_table(node.table, scope, path))
    yield from issues
    if issues:
        return
    rows = Scope(scope.schema, scope.allowed, scope.schema.resolve(node.table, scope.allowed))
    if node.fn != "count" and not node.column.strip():
        yield path, "incomplete", "Choose the column."
    elif node.fn != "count":
        column = Column(kind="column", column=node.column)
        yield from _typed(column, NUMBER_TYPES, "number", rows, path, depth + 1)
    if node.where:
        yield from _predicate(node.where, rows, f"{path}.where", depth + 1)


def _column(node: Column, scope: Scope, path: str) -> Iterator[Found]:
    if scope.table is None:
        yield path, "no_row", "A column is read only inside a row check."
    elif scope.column(node.column) is None:
        yield path, "unknown_column", f"Unknown column {node.column}."


def _value(node: Value, scope: Scope, path: str, depth: int = 0) -> Iterator[Found]:
    """A literal is checked by what it is compared with."""
    if depth > MAX_AST_DEPTH:
        yield path, "too_deep", f"Rules may be nested at most {MAX_AST_DEPTH} levels deep."
        return
    match node:
        case FieldRef(field=name) if not name.strip():
            yield path, "incomplete", "Choose a field."
        case FieldRef(field=name):
            yield from _field(name, scope, path)
        case Arithmetic():
            yield from _arithmetic(node, scope, path)
        case Aggregate():
            yield from _aggregate(node, scope, path)
        case Calc(args=args):
            for i, arg in enumerate(args):
                yield from _typed(
                    arg, NUMBER_TYPES, "number", scope, f"{path}.args[{i}]", depth + 1
                )
        case Abs(value=inner) | Round(value=inner):
            yield from _typed(inner, NUMBER_TYPES, "number", scope, f"{path}.value", depth + 1)
        case Agg():
            yield from _agg(node, scope, path, depth)
        case Column():
            yield from _column(node, scope, path)
        case DateDiff(start=start, end=end):
            yield from _typed(start, DATE_TYPES, "date", scope, f"{path}.start", depth + 1)
            yield from _typed(end, DATE_TYPES, "date", scope, f"{path}.end", depth + 1)
        case DateShift(value=inner):
            yield from _typed(inner, DATE_TYPES, "date", scope, f"{path}.value", depth + 1)
        case _:  # a literal or today
            return


def _legacy_aggregate(node: Aggregate, scope: Scope, path: str) -> Iterator[Found]:
    issues = list(_field(node.table, scope, path))
    if issues:
        yield from issues
        return
    leaf = scope.schema.resolve(node.table, scope.allowed)
    for column in (node.column, node.filter_column):
        if column.strip() and field_key(column) not in leaf.columns:
            yield path, "unknown_column", f"Unknown column {column} in {node.table}."
            return
    if leaf.template_type != TABLE_TYPE:
        yield path, "type_mismatch", f"{node.table} is not an object-array field."
    elif node.fn != "count_rows_where":
        found = leaf.columns[field_key(node.column)][1]
        if found not in NUMBER_TYPES:
            yield path, "type_mismatch", f"Sums need a number column; {node.column} is {found}."


def _filled(right: Value | None) -> bool:
    match right:
        case None:
            return False
        case FieldRef(field=text) | LiteralValue(value=text):
            return bool(text.strip())
        case _:
            return True


def _first_problem(
    node: Condition, scope: Scope, path: str, unary: bool, depth: int = 0
) -> Found | None:
    """What is incomplete (the left side first), then what is unknown."""
    if isinstance(node.left, FieldRef) and not node.left.field.strip():
        return path, "incomplete", "Choose a field on the left."
    issues = list(_value(node.left, scope, f"{path}.left", depth + 1))
    if incomplete := [issue for issue in issues if issue[1] == "incomplete"]:
        return incomplete[0]
    if not unary and not _filled(node.right):
        return path, "incomplete", "Enter a value or field on the right."
    if node.right is not None and not unary:
        issues += _value(node.right, scope, f"{path}.right", depth + 1)
    return issues[0] if issues else None


def _operator(node: Condition, kind: str | None, path: str) -> Found | None:
    if not kind or node.operator in operators_for(kind):
        return None
    return path, "operator", _operator_message(node.operator, kind)


# Why an operator does not fit a type, by whether the type is a list or a table (those take
# presence checks only).
_OPERATOR_MESSAGES = {
    True: "{kind} fields are lists: check them with EXISTS or IS_EMPTY.",
    False: "{operator} compares numbers or dates; the left side is {kind}.",
}


def _operator_message(operator: str, kind: str) -> str:
    return _OPERATOR_MESSAGES[is_collection(kind)].format(operator=operator, kind=kind)


def _literals(node: Condition, kind: str | None, path: str) -> Found | None:
    for side, is_right in ((node.left, False), (node.right, True)):
        if not isinstance(side, LiteralValue):
            continue
        if is_right and node.operator in ("IN", "NOT_IN"):
            parts = [part.strip() for part in side.value.split(",") if part.strip()]
            if not parts:
                return path, "bad_literal", f"{side.value!r} is not a {kind} value."
        else:
            parts = [side.value]
        try:
            for part in parts:
                literal(part, kind)
        except ValueError:
            return path, "bad_literal", f"{side.value!r} is not a {kind} value."
    return None


def _condition(node: Condition, scope: Scope, path: str, depth: int = 0) -> Iterator[Found]:
    """1.0's checks, in 1.0's order: what is incomplete, then unknown, then mistyped; the
    first problem only."""
    if depth > MAX_AST_DEPTH:
        yield path, "too_deep", f"Rules may be nested at most {MAX_AST_DEPTH} levels deep."
        return
    unary = node.operator in ("EXISTS", "IS_EMPTY")
    right = node.right
    left_type = static_type(node.left, scope)
    right_type = static_type(right, scope) if right else None
    kind = left_type or right_type
    problem = _first_problem(node, scope, path, unary, depth) or _operator(node, kind, path)
    if (
        problem is None
        and not unary
        and left_type is not None
        and right_type is not None
        and (
            (
                node.operator in _ORDERING_OPERATORS
                and _type_family(left_type) != _type_family(right_type)
            )
            or (
                node.operator in ("==", "!=")
                and bool({left_type, right_type} & DATE_TYPES)
                and "time" in {left_type, right_type}
            )
        )
    ):
        problem = (
            path,
            "type_mismatch",
            f"Cannot compare {left_type} with {right_type} using {node.operator}.",
        )
    if problem is None and not unary:
        problem = _literals(node, kind, path)
    if problem:
        yield problem


def _is_account(value: str) -> bool:
    try:
        normalise(value, "iban", "", Reader())
    except ValueError:
        return False
    return True


def _predicate(node: Predicate, scope: Scope, path: str, depth: int = 0) -> Iterator[Found]:
    if depth > MAX_AST_DEPTH:
        yield path, "too_deep", f"Rules may be nested at most {MAX_AST_DEPTH} levels deep."
        return
    match node:
        case Condition():
            yield from _condition(node, scope, path, depth)
        case All(predicates=items) | AnyOf(predicates=items):
            for i, item in enumerate(items):
                yield from _predicate(item, scope, f"{path}.predicates[{i}]", depth + 1)
        case ForEachRow(table=table, predicate=inner):
            if scope.table is not None:
                yield (
                    path,
                    "nested_row_check",
                    "Row checks cannot be nested inside another row check.",
                )
                return
            issues = list(_table(table, scope, path))
            yield from issues
            if not issues:
                rows = Scope(
                    scope.schema, scope.allowed, scope.schema.resolve(table, scope.allowed)
                )
                yield from _predicate(inner, rows, f"{path}.predicate", depth + 1)
        case TextEquals(left=a, right=b, normaliser=normaliser, scheme=scheme):
            yield from _value(a, scope, f"{path}.left", depth + 1)
            yield from _value(b, scope, f"{path}.right", depth + 1)
            if normaliser == "id":
                try:
                    id_validator(scheme)
                except ValueError as exc:
                    yield path, "bad_scheme", str(exc)
            if normaliser == "iban":
                for side in (a, b):
                    if isinstance(side, LiteralValue) and not _is_account(side.value):
                        message = f"{side.value!r} is not a valid IBAN or Moroccan RIB."
                        yield path, "bad_literal", message
        case Within(left=a, right=b):
            yield from _typed(a, DATE_TYPES, "date", scope, f"{path}.left", depth + 1)
            yield from _typed(b, DATE_TYPES, "date", scope, f"{path}.right", depth + 1)


def _validate_definition_header(definition: Definition) -> list[Issue]:
    issues: list[Issue] = []
    if definition.locale:
        try:
            locale_name(definition.locale)
        except ValueError:
            issues.append(
                Issue(
                    rule_id="",
                    path="locale",
                    code="bad_locale",
                    message=f"Unknown locale {definition.locale}.",
                )
            )
    try:
        zone(definition.timezone)
    except (ValueError, KeyError):
        issues.append(
            Issue(
                rule_id="",
                path="timezone",
                code="bad_timezone",
                message=f"Unknown time zone {definition.timezone}.",
            )
        )
    for idx, doc in enumerate(definition.documents):
        if schema_exceeds_depth(doc.schema_fields):
            issues.append(
                Issue(
                    rule_id="",
                    path=f"documents[{idx}].schema",
                    code="too_deep",
                    message=f"Schema fields may be nested at most {MAX_SCHEMA_DEPTH} levels deep.",
                )
            )
    return issues


def _validate_rule_issues(rule: Any, schema: Schema) -> list[Issue]:
    # As in 1.0, cross-document rules may read fields from any document regardless of applies_to.
    scope = Scope(schema, list(schema.documents))
    found: list[Found] = []
    if not rule.conditions:
        found.append(("conditions", "no_conditions", "Add at least one condition."))
    if rule.each and field_key(rule.each) not in schema.documents:
        found.append(("each", "unknown_document", f"No document is a {rule.each}."))
    for doc_id in rule.applies_to:
        if doc_id not in schema.ids:
            found.append(("appliesTo", "unknown_document", f"No document has id {doc_id}."))
    for i, condition in enumerate(rule.conditions):
        found += _predicate(condition, scope, f"conditions[{i}]")
    return [Issue(rule_id=rule.id, path=p, code=c, message=m) for p, c, m in found]


def validate_definition(definition: Definition) -> list[Issue]:
    """Every problem that keeps the definition from being saved; empty when it can be."""
    issues = _validate_definition_header(definition)
    schema = Schema.of(definition)
    for rule in definition.rules:
        issues.extend(_validate_rule_issues(rule, schema))
    return issues
