"""Check a definition's rules against a run's documents: one ``RuleResult`` per rule.

Every predicate ends ``passed``, ``failed``, ``skipped`` (a value or document is missing) or
``error`` (a value cannot be read or compared). A rule fails when any predicate fails; else it
is an error, skipped or passed, in that order.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation, Overflow, localcontext
from functools import reduce
from typing import Any, cast

from pydantic import JsonValue

from repody_rules.describe import describe
from repody_rules.model import (
    MAX_AST_DEPTH,
    MAX_DISPLAY_EXP,
    Abs,
    Agg,
    Aggregate,
    All,
    AnyOf,
    Arithmetic,
    ArithmeticOp,
    Calc,
    Column,
    Condition,
    DateDiff,
    DateShift,
    Definition,
    Document,
    Evaluated,
    FieldRef,
    ForEachRow,
    LiteralValue,
    Operator,
    Predicate,
    Round,
    Rule,
    RuleResult,
    Status,
    TextEquals,
    Today,
    Tolerance,
    Value,
    Within,
)
from repody_rules.schema import (
    Leaf,
    Schema,
    Scope,
    UnresolvedError,
    field_key,
    field_names,
    static_type,
)
from repody_rules.values import (
    DECIMAL,
    MISSING_VALUE,
    OVERFLOW,
    Invalid,
    Missing,
    Reader,
    aligned,
    as_date,
    between,
    literal,
    locale_name,
    normalise,
    number,
    shift,
    temporal_literal,
    text,
    zone,
)

MAX_TABLE_ROWS = 10_000

# Without a tolerance, == and != hold to the 9th decimal place (1.0's math.isclose); ordering is
# exact.
DEFAULT_TOLERANCE = Tolerance(abs=Decimal("1e-9"), rel=Decimal("1e-9"))
_WORST: dict[Status, int] = {"failed": 0, "error": 1, "skipped": 2, "passed": 3}
_ANY: dict[Status, int] = {"passed": 0, "error": 1, "skipped": 2, "failed": 3}
_CALC: dict[ArithmeticOp, Callable[[Decimal, Decimal], Decimal]] = {
    "+": DECIMAL.add,
    "-": DECIMAL.subtract,
    "*": DECIMAL.multiply,
    "/": DECIMAL.divide,
}


@dataclass(frozen=True, slots=True)
class Outcome:
    status: Status
    key: str
    params: dict[str, JsonValue]
    fields: tuple[str, ...] = ()
    left: str | None = None
    right: str | None = None
    tolerance: str | None = None
    rows: tuple[int, ...] = ()

    def but(
        self,
        *,
        fields: tuple[str, ...],
        key: str | None = None,
        params: dict[str, JsonValue] | None = None,
        rows: tuple[int, ...] | None = None,
    ) -> "Outcome":
        """This outcome with other fields and, optionally, another key, params or rows."""
        return Outcome(
            self.status,
            self.key if key is None else key,
            self.params if params is None else params,
            fields,
            self.left,
            self.right,
            self.tolerance,
            self.rows if rows is None else rows,
        )


@dataclass(frozen=True, slots=True)
class Env:
    """What a predicate reads: the rule's documents by type and, in a row check, the row."""

    scope: Scope
    reader: Reader
    docs: dict[str, list[Document]]
    today: date
    tolerance: Tolerance | None = None  # set on the condition or the rule
    rows: list[dict[str, Any]] | None = None
    index: int = 0

    def at(self, table: Leaf, rows: list[dict[str, Any]], index: int) -> "Env":
        """This environment on one row of ``table``."""
        scope = Scope(self.scope.schema, self.scope.allowed, table)
        return Env(scope, self.reader, self.docs, self.today, self.tolerance, rows, index)

    def but(
        self,
        *,
        tolerance: Tolerance | None = None,
        docs: dict[str, list[Document]] | None = None,
    ) -> "Env":
        """This environment with another tolerance (when given) or other documents."""
        return Env(
            self.scope,
            self.reader,
            self.docs if docs is None else docs,
            self.today,
            tolerance or self.tolerance,
            self.rows,
            self.index,
        )


def _show(value: object) -> str | None:
    match value:
        case None:
            return None
        case bool():
            return str(value).lower()
        case Decimal():
            return format(value, "f") if abs(value.adjusted()) <= MAX_DISPLAY_EXP else str(value)
        case date() | time():
            return value.isoformat()
        case list():
            return ", ".join(str(_show(item)) for item in cast(list[object], value))
        case _:
            return str(value)


# --- Reading values ---


def _cell(row: object, name: str) -> Any:
    """A key by its name, or by its ``field_key`` when the model spelled it differently."""
    if not isinstance(row, dict):
        return None
    items: dict[str, Any] = row  # pyright: ignore[reportUnknownVariableType]
    if name in items:
        return items[name]
    key = field_key(name)
    return next((value for k, value in items.items() if field_key(str(k)) == key), None)


def _locate(name: str, env: Env) -> tuple[Any, Leaf]:
    """A field's raw value in the one document of its type."""
    try:
        leaf = env.scope.schema.resolve(name, env.scope.allowed)
    except UnresolvedError:
        raise Missing("rules.unknown_field", field=name) from None
    found = env.docs.get(leaf.document_type, [])
    if not found:
        raise Missing("rules.missing_document", document_type=leaf.document_type)
    if len(found) > 1:
        raise Invalid(
            "rules.ambiguous_document", document_type=leaf.document_type, count=len(found)
        )
    data: Any = found[0].data
    for part in leaf.path:
        data = _cell(data, part)
    if data is None and len(leaf.path) > 1:
        data = _cell(found[0].data, ".".join(leaf.path))
    return data, leaf


def _table(name: str, env: Env) -> tuple[Leaf, list[dict[str, Any]]]:
    raw, leaf = _locate(name, env)
    table = env.reader.read(raw, leaf.template_type, name)
    if not isinstance(table, list):
        raise Missing(MISSING_VALUE, field=name)
    rows: list[dict[str, Any]] = [
        cast(dict[str, Any], row) for row in cast(list[object], table) if isinstance(row, dict)
    ]
    if len(rows) > MAX_TABLE_ROWS:
        raise Invalid("rules.too_many_rows", field=name, limit=MAX_TABLE_ROWS)
    return leaf, rows


def _raw(node: Value, env: Env, depth: int = 0) -> Any:
    """A value before its type is applied (what normalisers read)."""
    match node:
        case FieldRef(field=name):
            value, _ = _locate(name, env)
        case Column():
            value = _column(node, env, typed=False)
        case _:
            value = _value(node, env, None, depth)
    return env.reader.read(value, "verbatim-string", describe(node))


def _column(node: Column, env: Env, *, typed: bool = True) -> Any:
    if env.rows is None:
        raise Invalid("rules.no_row", column=node.column)
    index = env.index - (node.row == "previous")
    if index < 0:
        raise Missing("rules.no_previous_row", column=node.column)
    value = _cell(env.rows[index], node.column)
    found = env.scope.column(node.column)
    if not typed:
        return value
    return env.reader.read(value, found[1] if found else "verbatim-string", node.column)


def _number(node: Value, env: Env, depth: int = 0) -> Decimal:
    value = _value(node, env, "number", depth)
    if not isinstance(value, Decimal):
        raise Invalid("rules.type_mismatch", expected="number", value=_show(value))
    return value


def _calc(op: ArithmeticOp, numbers: list[Decimal]) -> Decimal:
    try:
        return reduce(_CALC[op], numbers)
    except ZeroDivisionError:  # DivisionByZero and 0 / 0
        raise Invalid("rules.division_by_zero") from None
    except (Overflow, InvalidOperation):
        raise Invalid(OVERFLOW) from None


def _legacy_sum(node: Aggregate, env: Env) -> Decimal:
    """1.0's aggregates: rows whose filter column contains the text (case ignored); a summed
    cell that is not a JSON number adds nothing."""
    if env.rows is not None:
        raise Invalid("rules.nested_row_check")
    _, rows = _table(node.table, env)
    needle = node.filter_contains.strip().casefold()
    if node.fn != "sum_rows" and needle and node.filter_column:
        rows = [r for r in rows if needle in str(_cell(r, node.filter_column) or "").casefold()]
    if node.fn == "count_rows_where":
        return Decimal(len(rows))

    def _cell_num(raw: Any) -> Decimal | None:
        if isinstance(raw, str) and env.reader.locale:
            try:
                return env.reader.amount(raw)
            except ValueError:
                return None
        return number(raw)

    cells = (_cell_num(_cell(row, node.column)) for row in rows)
    return sum((cell for cell in cells if cell is not None), Decimal(0))


def _selected(node: Agg, env: Env, depth: int = 0) -> list[Env]:
    """Each row of the table that ``where`` holds on; an error in it stops the aggregate."""
    leaf, rows = _table(node.table, env)
    selected: list[Env] = []
    for index in range(len(rows)):
        row_env = env.at(leaf, rows, index)
        outcome = _check(node.where, row_env, depth + 1) if node.where else None
        if outcome and outcome.status == "error":
            raise Invalid(outcome.key, **outcome.params)
        if outcome is None or outcome.status == "passed":
            selected.append(row_env)
    return selected


def _cell_number(column: str, row_env: Env) -> Decimal | None:
    """A row's cell as a number; None when it is empty."""
    try:
        return _number(Column(kind="column", column=column), row_env)
    except Invalid:
        raise
    except Missing:
        return None


def _agg(node: Agg, env: Env, depth: int = 0) -> Decimal:
    if env.rows is not None:
        raise Invalid("rules.nested_row_check")
    selected = _selected(node, env, depth)
    if node.fn == "count":
        return Decimal(len(selected))
    found = (_cell_number(node.column, row_env) for row_env in selected)
    cells = [cell for cell in found if cell is not None]
    if node.fn == "sum":
        return reduce(DECIMAL.add, cells, Decimal(0))
    if not cells:
        raise Missing(MISSING_VALUE, field=f"{node.table}.{node.column}")
    return min(cells) if node.fn == "min" else max(cells)


def _value(node: Value, env: Env, hint: str | None, depth: int = 0) -> Any:
    """A value node's value. ``hint`` types a literal (the other side's type)."""
    if depth > MAX_AST_DEPTH:
        raise Invalid("rules.too_deep")
    match node:
        case FieldRef(field=name):
            raw, leaf = _locate(name, env)
            return env.reader.read(raw, leaf.template_type, name)
        case LiteralValue(value=raw):
            try:
                return literal(raw, hint)
            except ValueError:
                raise Invalid("rules.bad_literal", value=raw) from None
        case Column():
            return _column(node, env)
        case Arithmetic(op=op, left=a, right=b):
            return _calc(op, [_number(a, env, depth + 1), _number(b, env, depth + 1)])
        case Calc(op=op, args=args):
            return _calc(op, [_number(arg, env, depth + 1) for arg in args])
        case Abs(value=inner):
            return abs(_number(inner, env, depth + 1))
        case Round(value=inner, places=places, mode=mode):
            return _number(inner, env, depth + 1).quantize(
                Decimal(1).scaleb(-places), rounding=mode
            )
        case Aggregate():
            return _legacy_sum(node, env)
        case Agg():
            return _agg(node, env, depth)
        case Today():
            return env.today
        case DateDiff(unit=unit, start=start, end=end):
            first, last = (_date(v, env, depth + 1) for v in (start, end))
            return Decimal(between(first, last, unit))
        case DateShift(value=inner, days=days, months=months, years=years):
            target = (
                _date(inner, env, depth + 1)
                if isinstance(inner, LiteralValue)
                else _value(inner, env, None, depth + 1)
            )
            try:
                return shift(target, days, months, years)
            except OverflowError:
                raise Invalid(OVERFLOW) from None


def _date(node: Value, env: Env, depth: int = 0) -> date:
    if isinstance(node, LiteralValue):
        try:
            return as_date(temporal_literal(node.value), env.reader.tz)
        except ValueError:
            raise Invalid("rules.bad_literal", value=node.value) from None
    return as_date(_value(node, env, "date", depth), env.reader.tz)


# --- Predicates ---


def _close(a: Decimal, b: Decimal, tolerance: Tolerance) -> bool:
    scale = max(abs(a), abs(b))
    return abs(a - b) <= max(tolerance.abs or 0, (tolerance.rel or 0) * scale)


def _equal(a: Any, b: Any, env: Env) -> bool:
    if isinstance(a, Decimal) and isinstance(b, (int, float)) and not isinstance(b, bool):
        b = number(b)
    elif isinstance(b, Decimal) and isinstance(a, (int, float)) and not isinstance(a, bool):
        a = number(a)
    if isinstance(a, Decimal) and isinstance(b, Decimal):
        return _close(a, b, env.tolerance or DEFAULT_TOLERANCE)
    if isinstance(a, str) and isinstance(b, str):
        return text(a) == text(b)
    if isinstance(a, date | time) and isinstance(b, date | time):
        a, b = aligned(a, b, env.reader.tz)
        return a == b
    return a == b  # text and a number are not equal (1.0)


def _order(a: Any, b: Any) -> tuple[bool, bool]:
    """Whether ``a`` is below and above ``b``; TypeError when they cannot be ordered."""
    return bool(a < b), bool(a > b)


def _holds(op: Operator, a: Any, b: Any, env: Env) -> bool:
    match op:
        case "==" | "!=":
            return _equal(a, b, env) == (op == "==")
        case "IN" | "NOT_IN":
            if isinstance(b, str):  # part of a text field's value
                found = text(str(_show(a))) in text(b)
            elif isinstance(b, list):
                found = any(_equal(a, item, env) for item in b)  # pyright: ignore[reportUnknownVariableType]
            else:
                raise TypeError("IN needs a list or a text")
            return found == (op == "IN")
        case _:
            close = False
            if isinstance(a, Decimal) and isinstance(b, Decimal) and env.tolerance:
                close = _close(a, b, env.tolerance)
            elif isinstance(a, date | time) and isinstance(b, date | time):
                a, b = aligned(a, b, env.reader.tz)
            below, above = _order(a, b)
            return {
                ">": above and not close,
                ">=": above or close or not below,
                "<": below and not close,
                "<=": below or close or not above,
            }[op]


def _present(node: Value, env: Env, hint: str | None, depth: int = 0) -> bool:
    """Whether a value was extracted (a missing document still skips the check)."""
    try:
        _value(node, env, hint, depth)
    except Invalid:
        raise
    except Missing as missing:
        if missing.key != MISSING_VALUE:
            raise
        return False
    return True


def _right(node: Condition, env: Env, left_type: str | None, depth: int = 0) -> Any:
    """The right side; a literal ``IN`` list is the comma-separated values."""
    match node.right:
        case None:
            raise Missing("rules.incomplete")
        case LiteralValue(value=raw) if node.operator in ("IN", "NOT_IN"):
            try:
                return [literal(part, left_type) for part in raw.split(",") if part.strip()]
            except ValueError:
                raise Invalid("rules.bad_literal", value=raw) from None
        case _:
            return _value(node.right, env, left_type, depth)


def _compare(node: Condition, env: Env, depth: int = 0) -> Outcome:
    env = env.but(tolerance=node.tolerance)
    left_type = static_type(node.left, env.scope)
    right_type = static_type(node.right, env.scope) if node.right else None
    if node.operator in ("EXISTS", "IS_EMPTY"):
        present = _present(node.left, env, right_type, depth + 1)
        return _done(present == (node.operator == "EXISTS"), node)
    left = _value(node.left, env, right_type, depth + 1)
    right = _right(node, env, left_type, depth + 1)
    tolerance = env.tolerance
    if tolerance is None and node.operator in ("==", "!=", "IN", "NOT_IN"):
        tolerance = DEFAULT_TOLERANCE
    if not isinstance(left, Decimal):
        tolerance = None
    return _done(
        _holds(node.operator, left, right, env),
        node,
        left=_show(left),
        right=_show(right),
        tolerance=describe(tolerance) if tolerance else None,
    )


def _done(
    holds: bool,
    node: Predicate,
    left: str | None = None,
    right: str | None = None,
    tolerance: str | None = None,
) -> Outcome:
    status: Status = "passed" if holds else "failed"
    params: dict[str, JsonValue] = {"condition": node.id} if node.id else {}
    fields = tuple(dict.fromkeys(field_names(node)))
    return Outcome(status, f"rules.{status}", params, fields, left, right, tolerance)


def _combine(outcomes: list[Outcome], order: dict[Status, int]) -> Outcome:
    """The deciding outcome, with the fields of every outcome that decided alike."""
    if not outcomes:
        return Outcome("passed", "rules.passed", {})
    first = min(outcomes, key=lambda o: order[o.status])
    alike = (o for o in outcomes if o.status == first.status)
    fields = (f for o in (alike if first.status == "failed" else outcomes) for f in o.fields)
    return first.but(fields=tuple(dict.fromkeys(fields)))


def _rows(node: ForEachRow, env: Env, depth: int = 0) -> Outcome:
    if env.rows is not None:
        raise Invalid("rules.nested_row_check")
    leaf, rows = _table(node.table, env)
    outcomes = [_check(node.predicate, env.at(leaf, rows, i), depth + 1) for i in range(len(rows))]
    # The first row has no previous row: a running-balance check starts at the second.
    counted = [o for o in outcomes if o.key != "rules.no_previous_row"]
    failing = tuple(i for i, o in enumerate(outcomes) if o.status == "failed")
    result = _combine(counted, _WORST)
    fields = tuple(dict.fromkeys((node.table, *result.fields)))
    if failing:
        params: dict[str, JsonValue] = {"table": node.table, "count": len(failing)}
        return result.but(key="rules.rows_failed", params=params, fields=fields, rows=failing)
    return result.but(fields=fields)


def _check(node: Predicate, env: Env, depth: int = 0) -> Outcome:
    try:
        if depth > MAX_AST_DEPTH:
            raise Invalid("rules.too_deep")
        match node:
            case Condition():
                return _compare(node, env, depth)
            case All(predicates=items) | AnyOf(predicates=items):
                order = _WORST if isinstance(node, All) else _ANY
                return _combine([_check(item, env, depth + 1) for item in items], order)
            case ForEachRow():
                return _rows(node, env, depth)
            case TextEquals(left=a, right=b, normaliser=normaliser, scheme=scheme):
                pair: list[object] = []
                for side in (a, b):
                    raw = _raw(side, env, depth + 1)
                    try:
                        pair.append(normalise(raw, normaliser, scheme, env.reader))
                    except ValueError:
                        raise Invalid("rules.unparseable", value=_show(raw)) from None
                return _done(pair[0] == pair[1], node, left=_show(pair[0]), right=_show(pair[1]))
            case Within(left=a, right=b, amount=amount, unit=unit):
                first, second = _date(a, env, depth + 1), _date(b, env, depth + 1)
                gap = abs(between(first, second, unit))
                return _done(gap <= amount, node, left=_show(first), right=_show(second))
    except Invalid as invalid:
        return _stopped("error", invalid, node)
    except Missing as missing:
        return _stopped("skipped", missing, node)
    except (TypeError, ValueError):
        return _stopped("error", Invalid("rules.type_mismatch"), node)
    except ZeroDivisionError:
        return _stopped("error", Invalid("rules.division_by_zero"), node)
    except ArithmeticError:  # a number past 28 digits
        return _stopped("error", Invalid(OVERFLOW), node)


def _stopped(status: Status, why: Missing, node: Predicate) -> Outcome:
    return Outcome(status, why.key, why.params, tuple(dict.fromkeys(field_names(node))))


# --- Rules ---


def _per_document(rule: Rule, scope: Scope) -> str | None:
    """The document type a rule is checked once per document of: ``each``, or the one type
    an intra-document rule reads."""
    if rule.each:
        return field_key(rule.each)
    if rule.scope != "intra":
        return None
    types: set[str] = set()
    for name in field_names(All(kind="all", predicates=rule.conditions)):
        try:
            types.add(scope.schema.resolve(name, scope.allowed).document_type)
        except UnresolvedError:
            continue
    return types.pop() if len(types) == 1 else None


def _result(rule: Rule, outcome: Outcome) -> RuleResult:
    return RuleResult(
        rule_id=rule.id,
        rule_version=rule.version,
        status=outcome.status,
        action=rule.severity,
        expression=describe(rule),
        evaluated=Evaluated(left=outcome.left, right=outcome.right, tolerance=outcome.tolerance),
        fields=list(outcome.fields),
        rows=list(outcome.rows) or None,
        message_key=outcome.key,
        params=outcome.params,
    )


def evaluate_rule(rule: Rule, env: Env) -> RuleResult:
    if not rule.conditions:
        return _result(rule, Outcome("skipped", "rules.no_conditions", {}))
    env = env.but(tolerance=rule.tolerance)
    every: Predicate = All(kind="all", predicates=rule.conditions)
    each = _per_document(rule, env.scope)
    if each is None:
        return _result(rule, _check(every, env))
    documents = env.docs.get(each, [])
    if not documents:
        fields = tuple(dict.fromkeys(field_names(every)))
        missing = Outcome("skipped", "rules.missing_document", {"document_type": each}, fields)
        return _result(rule, missing)
    outcomes = [_check(every, env.but(docs={**env.docs, each: [d]})) for d in documents]
    outcome = _combine(outcomes, _WORST)
    if outcome.status == "failed" and len(documents) > 1:
        failed = [d.id or str(i) for i, d in enumerate(documents) if outcomes[i].status == "failed"]
        params: dict[str, JsonValue] = {**outcome.params, "documents": list[JsonValue](failed)}
        outcome = outcome.but(fields=outcome.fields, params=params)
    return _result(rule, outcome)


def evaluate(
    definition: Definition, documents: Iterable[Document], *, received_at: datetime
) -> list[RuleResult]:
    """Every rule of the definition on the run's documents (one entry per uploaded file).

    ``received_at`` is when the documents were received; its day is what ``today`` means in a rule.
    """
    schema = Schema.of(definition)
    by_type: dict[str, list[Document]] = {}
    for doc in documents:
        by_type.setdefault(field_key(doc.document_type), []).append(doc)
    try:
        locale = locale_name(definition.locale) if definition.locale else None
        reader = Reader(locale, zone(definition.timezone))
        today = as_date(received_at, reader.tz)
    except (ValueError, KeyError):
        return [
            _result(rule, Outcome("error", "rules.bad_definition", {})) for rule in definition.rules
        ]
    with localcontext(DECIMAL):  # every operation traps, at 28 digits
        return [
            evaluate_rule(rule, Env(Scope(schema, schema.allowed(rule)), reader, by_type, today))
            for rule in definition.rules
        ]
