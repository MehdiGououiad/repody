"""Rules read aloud, for the builder and the results: ``subtotal + tax == total``.

1.0's conditions read exactly as before; every node has a form, and a node the builder left
empty shows ``?``.
"""

import json
from decimal import Decimal, InvalidOperation

from repody_rules.model import (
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


def _tolerance(tolerance: Tolerance) -> str:
    parts = [f"± {tolerance.abs.normalize():f}"] if tolerance.abs is not None else []
    if tolerance.rel is not None:
        parts.append(f"± {(tolerance.rel * 100).normalize():f}%")
    return " or ".join(parts) or "exact"


def _shift(node: DateShift) -> str:
    parts = [(node.years, "years"), (node.months, "months"), (node.days, "days")]
    moves = [f"{'-' if n < 0 else '+'} {abs(n)} {unit}" for n, unit in parts if n]
    return " ".join([describe(node.value), *moves])


def _aggregate(node: Aggregate) -> str:
    args = [node.table] if node.fn == "count_rows_where" else [node.table, node.column]
    if node.fn != "sum_rows":
        args += [node.filter_column, f'contains "{node.filter_contains}"']
    return f"{node.fn}({', '.join(args)})"


def _agg(node: Agg) -> str:
    of = node.table if node.fn == "count" else f"{node.table}.{node.column}"
    where = f" where {describe(node.where)}" if node.where else ""
    return f"{node.fn}({of}{where})"


def _value(node: Value, nested: bool) -> str:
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
            text = f" {op} ".join(_value(arg, True) for arg in args)
            return f"({text})" if nested else text
        case Abs(value=inner):
            return f"abs({describe(inner)})"
        case Round(value=inner, places=places):
            return f"round({describe(inner)}, {places})"
        case Agg():
            return _agg(node)
        case Column(column=column, row=row):
            return f"previous {column}" if row == "previous" else column
        case DateDiff(unit=unit, start=start, end=end):
            return f"{unit} from {describe(start)} to {describe(end)}"
        case DateShift():
            text = _shift(node)
            return f"({text})" if nested else text


def _predicate(node: Predicate) -> str:
    match node:
        case Condition(left=left, operator=operator, right=right):
            text = f"{describe(left)} {operator}"
            if operator not in ("EXISTS", "IS_EMPTY"):
                text += f" {describe(right) if right else '?'}"
            return f"{text} ({_tolerance(node.tolerance)})" if node.tolerance else text
        case All(predicates=items):
            return "(" + " and ".join(map(describe, items)) + ")"
        case AnyOf(predicates=items):
            return "(" + " or ".join(map(describe, items)) + ")"
        case ForEachRow(table=table, predicate=inner):
            return f"for each row of {table}: {describe(inner)}"
        case TextEquals(left=a, right=b, normaliser=normaliser):
            return f"{describe(a)} matches {describe(b)} as {normaliser}"
        case Within(left=a, right=b, amount=amount, unit=unit):
            return f"{describe(a)} within {amount} {unit} of {describe(b)}"


def describe(node: Rule | Predicate | Value | Tolerance) -> str:
    """A readable sentence for a rule, a predicate, a value or a tolerance."""
    match node:
        case Rule(conditions=conditions, each=each):
            text = " and ".join(map(describe, conditions))
            return f"for each {each}: {text}" if each else text
        case Tolerance():
            return _tolerance(node)
        case Condition() | All() | AnyOf() | ForEachRow() | TextEquals() | Within():
            return _predicate(node)
        case _:
            return _value(node, False)
