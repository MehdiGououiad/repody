"""Rules as the workflow builder writes them, the documents they read, and what they return.

A rule is a list of predicates that must all hold. The first predicate kind is the original
condition (``left operator right``, no ``kind`` on the wire); every later kind is additive,
so a stored rule keeps its JSON and its meaning.
"""

from decimal import Decimal
from typing import Annotated, Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Discriminator, Field, JsonValue, Tag, field_validator
from pydantic.alias_generators import to_camel

MAX_AST_DEPTH = 12
MAX_SCHEMA_DEPTH = 8
MAX_DISPLAY_EXP = 30
MAX_TOLERANCE_EXP = 30

Operator = Literal["==", "!=", ">", ">=", "<", "<=", "IN", "NOT_IN", "EXISTS", "IS_EMPTY"]
ArithmeticOp = Literal["+", "-", "*", "/"]
AggregateFn = Literal["sum_rows", "sum_rows_where", "count_rows_where"]
AggFn = Literal["sum", "min", "max", "count"]
DateUnit = Literal["days", "months", "years"]
Rounding = Literal[
    "ROUND_HALF_EVEN", "ROUND_HALF_UP", "ROUND_HALF_DOWN", "ROUND_UP", "ROUND_DOWN",
    "ROUND_CEILING", "ROUND_FLOOR",
]  # fmt: skip
Normaliser = Literal["text", "amount", "iban", "bic", "vat", "id", "name", "date"]
Severity = Literal["reject", "flag"]
Scope = Literal["intra", "cross"]
Status = Literal["passed", "failed", "skipped", "error"]

UNARY_OPERATORS = frozenset({"EXISTS", "IS_EMPTY"})

Name = Annotated[str, Field(max_length=200)]
Text = Annotated[str, Field(max_length=20_000)]
Id = Annotated[str, Field(max_length=64)]


def _none(value: object) -> bool:
    return value is None


def _added() -> Any:
    """A field added after 1.0: left out of the JSON while unset, so a stored rule dumps
    unchanged."""
    return Field(default=None, exclude_if=_none)


class Model(BaseModel):
    """camelCase on the wire, snake_case in Python (as the platform's API models)."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        validate_by_name=True,
        validate_by_alias=True,
        serialize_by_alias=True,
        str_strip_whitespace=True,
    )


class Tolerance(Model):
    """How far apart two numbers may be and still be equal: ``abs``, ``rel`` (of the larger
    magnitude), or both (the wider wins)."""

    abs: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    rel: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)

    @field_validator("abs", "rel")
    @classmethod
    def _finite_and_bounded(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and (
            not value.is_finite() or abs(value.adjusted()) > MAX_TOLERANCE_EXP
        ):
            raise ValueError("Tolerance exponent is out of range.")
        return value


# --- Values ---


class FieldRef(Model):
    """A schema field: ``total``, ``invoice.total`` or, nested, ``invoice.address.city``."""

    kind: Literal["field"] = "field"
    field: Name = ""


class LiteralValue(Model):
    """Text typed by the user, read as the type of what it is compared with (a number in
    ``calc``)."""

    kind: Literal["literal"] = "literal"
    value: Text = ""


class Arithmetic(Model):
    """``left op right`` on two number fields (the 1.0 form; ``calc`` is the general one)."""

    kind: Literal["arithmetic"] = "arithmetic"
    op: ArithmeticOp = "+"
    left: FieldRef = Field(default_factory=FieldRef)
    right: FieldRef = Field(default_factory=FieldRef)


class Aggregate(Model):
    """Sum or count an object-array field's rows, filtered by text a column contains (1.0)."""

    kind: Literal["aggregate"] = "aggregate"
    fn: AggregateFn = "sum_rows"
    table: Name = ""
    column: Name = ""
    filter_column: Name = ""
    filter_contains: Name = ""


class Calc(Model):
    """``args[0] op args[1] op …`` from left to right."""

    kind: Literal["calc"]
    op: ArithmeticOp
    args: list["Value"] = Field(min_length=2, max_length=20)


class Abs(Model):
    kind: Literal["abs"]
    value: "Value"


class Round(Model):
    kind: Literal["round"]
    value: "Value"
    places: int = Field(default=2, ge=0, le=10)
    mode: Rounding = "ROUND_HALF_EVEN"


class Agg(Model):
    """sum, min or max of a column, or count of rows, over the rows ``where`` holds."""

    kind: Literal["agg"]
    fn: AggFn
    table: Name
    column: Name = ""
    where: "Predicate | None" = _added()


class Column(Model):
    """A cell of the row being checked (``for_each_row``, ``agg.where``), or of the row before."""

    kind: Literal["column"]
    column: Name
    row: Literal["current", "previous"] = "current"


class DateDiff(Model):
    """Whole ``unit``s from ``start`` to ``end`` (negative when ``end`` is earlier)."""

    kind: Literal["date_diff"]
    unit: DateUnit = "days"
    start: "Value"
    end: "Value"


class DateShift(Model):
    kind: Literal["date_shift"]
    value: "Value"
    days: int = 0
    months: int = 0
    years: int = 0


class Today(Model):
    """The day the documents were received, in the definition's time zone. The caller gives it, so
    checking a case again later returns the same result."""

    kind: Literal["today"]


Value = Annotated[
    FieldRef | LiteralValue | Arithmetic | Aggregate | Calc | Abs | Round | Agg | Column
    | DateDiff | DateShift | Today,
    Field(discriminator="kind"),
]  # fmt: skip


# --- Predicates ---


class Condition(Model):
    """``left operator right``. ``tolerance`` applies when both sides are numbers."""

    id: Id = ""
    left: Value = Field(default_factory=FieldRef)
    operator: Operator = "=="
    right: Value | None = None
    tolerance: Tolerance | None = _added()


class All(Model):
    kind: Literal["all"]
    id: Id = ""
    predicates: list["Predicate"] = Field(min_length=1, max_length=50)


class AnyOf(Model):
    kind: Literal["any"]
    id: Id = ""
    predicates: list["Predicate"] = Field(min_length=1, max_length=50)


class ForEachRow(Model):
    """``predicate`` holds on every row of ``table``; each failing row is reported."""

    kind: Literal["for_each_row"]
    id: Id = ""
    table: Name
    predicate: "Predicate"


class TextEquals(Model):
    """Both sides are the same once normalised (``scheme`` names the python-stdnum module of
    the ``id`` normaliser, e.g. ``fr.siren``)."""

    kind: Literal["text_equals"]
    id: Id = ""
    left: Value
    right: Value
    normaliser: Normaliser = "text"
    scheme: Name = ""


class Within(Model):
    """Two dates at most ``amount`` ``unit``s apart, in either order."""

    kind: Literal["within"]
    id: Id = ""
    left: Value
    right: Value
    amount: int = Field(ge=0)
    unit: DateUnit = "days"


def _predicate_kind(value: object) -> str:
    """A predicate's tag: its ``kind``, or ``compare`` for a 1.0 condition (it has none)."""
    if isinstance(value, dict):
        kind = cast(dict[str, object], value).get("kind")
    else:
        kind: object = getattr(value, "kind", None)
    return kind if isinstance(kind, str) else "compare"


Predicate = Annotated[
    Annotated[Condition, Tag("compare")]
    | Annotated[All, Tag("all")]
    | Annotated[AnyOf, Tag("any")]
    | Annotated[ForEachRow, Tag("for_each_row")]
    | Annotated[TextEquals, Tag("text_equals")]
    | Annotated[Within, Tag("within")],
    Discriminator(_predicate_kind),
]


class Rule(Model):
    """A rule passes when every predicate holds on the documents it applies to.

    ``each`` names a document type the rule checks once per uploaded document of that type
    (``each payslip``); an intra-document rule is checked per document without it.
    """

    id: Id
    name: Name = ""
    scope: Scope = "intra"
    applies_to: list[Id] = Field(default_factory=list[Id], max_length=20)
    severity: Severity = "reject"
    conditions: list[Predicate] = Field(default_factory=list[Predicate], max_length=50)
    version: int | None = _added()
    tolerance: Tolerance | None = _added()
    each: Name | None = _added()


# --- The definition and the documents ---


class SchemaField(Model):
    name: Name = ""
    template_type: Name = "verbatim-string"
    children: list["SchemaField"] = Field(default_factory=list["SchemaField"], max_length=300)


class DocumentDef(Model):
    id: Id
    document_type: Name = ""
    schema_fields: list[SchemaField] = Field(default_factory=list[SchemaField], alias="schema")


class Definition(Model):
    """The part of a workflow definition rules read; other keys are ignored. ``locale`` (e.g.
    ``de-DE``) lets numbers and dates extracted as text be parsed; ``timezone`` places
    date-times written without an offset (UTC by default)."""

    documents: list[DocumentDef] = Field(default_factory=list[DocumentDef], max_length=50)
    rules: list[Rule] = Field(default_factory=list[Rule], max_length=200)
    locale: Name | None = _added()
    timezone: Name | None = _added()


class Document(Model):
    """One uploaded file's extracted values (the model's JSON object, nested as the schema).
    A key may also be a leaf's dotted path (``address.city``), as a maker's correction is."""

    id: Id = ""
    document_type: Name
    data: dict[str, Any] = Field(default_factory=dict)


# --- Results ---


class Evaluated(Model):
    left: str | None = None
    right: str | None = None
    tolerance: str | None = None


class RuleResult(Model):
    rule_id: str
    rule_version: int | None = None
    status: Status
    action: Severity
    expression: str
    evaluated: Evaluated = Field(default_factory=Evaluated)
    fields: list[str] = Field(default_factory=list[str])
    rows: list[int] | None = None
    message_key: str
    params: dict[str, JsonValue] = Field(default_factory=dict)


class Issue(Model):
    """Why a definition cannot be saved: ``path`` locates the node (``conditions[0].left``)."""

    rule_id: str
    path: str
    code: str
    message: str
