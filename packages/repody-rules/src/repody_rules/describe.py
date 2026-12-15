"""Rules read aloud, for the builder and the results: ``subtotal + tax == total``.

1.0's conditions read exactly as before; every node has a form, and a node the builder left
empty shows ``?``.
"""

import json
from decimal import Decimal, InvalidOperation

from repody_rules.model import (
    MAX_AST_DEPTH,
    MAX_DISPLAY_EXP,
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
    FieldRef,
    ForEachRow,
    LiteralValue,
    Predicate,
    Round,
    Rule,
    TextEquals,
    Today,
    Tolerance,
    Value,
    Within,
)


def _literal(value: str) -> str:
    try:
        Decimal(value)
    except InvalidOperation:
        return json.dumps(value, ensure_ascii=False)
    return value


def _format_decimal(value: Decimal) -> str:
    norm = value.normalize()
    return f"{norm:f}" if abs(norm.adjusted()) <= MAX_DISPLAY_EXP else str(norm)


def _tolerance(tolerance: Tolerance) -> str:
    parts = [f"± {_format_decimal(tolerance.abs)}"] if tolerance.abs is not None else []
    if tolerance.rel is not None:
        parts.append(f"± {_format_decimal(tolerance.rel * 100)}%")
    return " or ".join(parts) or "exact"


def _shift(node: DateShift, depth: int) -> str:
    parts = [(node.years, "years"), (node.months, "months"), (node.days, "days")]
    moves = [f"{'-' if n < 0 else '+'} {abs(n)} {unit}" for n, unit in parts if n]
    return " ".join([_node_text(node.value, depth + 1), *moves])


def _aggregate(node: Aggregate) -> str:
    args = [node.table] if node.fn == "count_rows_where" else [node.table, node.column]
    if node.fn != "sum_rows":
        args += [node.filter_column, f'contains "{node.filter_contains}"']
    return f"{node.fn}({', '.join(args)})"


def _agg(node: Agg, depth: int) -> str:
    of = node.table if node.fn == "count" else f"{node.table}.{node.column}"
    where = f" where {_node_text(node.where, depth + 1)}" if node.where else ""
    return f"{node.fn}({of}{where})"


def _value(node: Value, nested: bool, depth: int = 0) -> str:
    if depth > MAX_AST_DEPTH:
        return "…"
    match node:
        case FieldRef(field=name):
            return name or "?"
        case LiteralValue(value=value):
            return _literal(value)
        case Arithmetic(op=op, left=a, right=b):
            return f"{a.field or '?'} {op} {b.field or '?'}"
        case Aggregate():
            return _aggregate(node)
        case Calc(op=op, args=args):
            text = f" {op} ".join(_value(arg, True, depth + 1) for arg in args)
            return f"({text})" if nested else text
        case Abs(value=inner):
            return f"abs({_node_text(inner, depth + 1)})"
        case Round(value=inner, places=places):
            return f"round({_node_text(inner, depth + 1)}, {places})"
        case Agg():
            return _agg(node, depth)
        case Column(column=column, row=row):
            return f"previous {column}" if row == "previous" else column
        case DateDiff(unit=unit, start=start, end=end):
            return f"{unit} from {_node_text(start, depth + 1)} to {_node_text(end, depth + 1)}"
        case DateShift():
            text = _shift(node, depth)
            return f"({text})" if nested else text
        case Today():
            return "today"


def _predicate(node: Predicate, depth: int = 0) -> str:
    if depth > MAX_AST_DEPTH:
        return "…"
    match node:
        case Condition(left=left, operator=operator, right=right):
            text = f"{_node_text(left, depth + 1)} {operator}"
            if operator not in ("EXISTS", "IS_EMPTY"):
                text += f" {_node_text(right, depth + 1) if right else '?'}"
            return f"{text} ({_tolerance(node.tolerance)})" if node.tolerance else text
        case All(predicates=items):
            return "(" + " and ".join(_node_text(item, depth + 1) for item in items) + ")"
        case AnyOf(predicates=items):
            return "(" + " or ".join(_node_text(item, depth + 1) for item in items) + ")"
        case ForEachRow(table=table, predicate=inner):
            return f"for each row of {table}: {_node_text(inner, depth + 1)}"
        case TextEquals(left=a, right=b, normaliser=normaliser):
            return f"{_node_text(a, depth + 1)} matches {_node_text(b, depth + 1)} as {normaliser}"
        case Within(left=a, right=b, amount=amount, unit=unit):
            return (
                f"{_node_text(a, depth + 1)} within {amount} {unit} of {_node_text(b, depth + 1)}"
            )


def _node_text(node: Rule | Predicate | Value | Tolerance, depth: int) -> str:
    if depth > MAX_AST_DEPTH:
        return "…"
    match node:
        case Rule(conditions=conditions, each=each):
            text = " and ".join(_node_text(c, depth) for c in conditions)
            return f"for each {each}: {text}" if each else text
        case Tolerance():
            return _tolerance(node)
        case Condition() | All() | AnyOf() | ForEachRow() | TextEquals() | Within():
            return _predicate(node, depth)
        case _:
            return _value(node, False, depth)


def describe(node: Rule | Predicate | Value | Tolerance) -> str:
    """A readable sentence for a rule, a predicate, a value or a tolerance."""
    return _node_text(node, 0)
