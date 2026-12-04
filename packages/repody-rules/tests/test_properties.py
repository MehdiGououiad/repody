"""Properties of the normalisers and of decimal arithmetic (Hypothesis, derandomised)."""

from decimal import Decimal

from babel.numbers import format_decimal
from helpers import calc, col, cond, definition, field, lit, rule, run, schema
from hypothesis import given, settings
from hypothesis import strategies as st
from stdnum import iban

from repody_rules.values import Reader, normalise

settings.register_profile("repody", deadline=None, derandomize=True, max_examples=150)
settings.load_profile("repody")

json_values = st.recursive(
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats()
    | st.text(max_size=12)
    | st.sampled_from(["1.250,00", "2024-13-45", "15/01/2024", "nan", "1e999", "10:00"]),
    lambda inner: (
        st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=6), inner, max_size=3)
    ),
    max_leaves=8,
)
EVERY_TYPE = schema(
    n="number",
    i="integer",
    d="date",
    t="date-time",
    h="time",
    b="boolean",
    s="string",
    rows={"x": "number", "y": "date"},
)
ANY_RULES = [
    rule(cond(field(a), op, field(b)))
    for a in ("n", "d", "t", "h", "b", "s")
    for b in ("i", "d", "s")
    for op in ("==", ">", "IN")
] + [
    rule(cond({"kind": "round", "value": calc("/", field("n"), field("i"))}, "<", lit("1"))),
    rule(cond({"kind": "date_diff", "start": field("d"), "end": field("t")}, ">", lit("1"))),
    rule(cond({"kind": "agg", "fn": "max", "table": "rows", "column": "x"}, ">=", field("n"))),
    rule(
        {
            "kind": "for_each_row",
            "table": "rows",
            "predicate": {"kind": "within", "left": col("y"), "right": field("d"), "amount": 3},
        }
    ),
    rule({"kind": "text_equals", "left": field("s"), "right": field("n"), "normaliser": "amount"}),
    rule({"kind": "text_equals", "left": field("s"), "right": field("d"), "normaliser": "date"}),
]
FIELDS = st.sampled_from(["n", "i", "d", "t", "h", "b", "s", "rows"])


@given(st.dictionaries(FIELDS, json_values), st.sampled_from([None, "fr", "de-DE"]))
def test_any_extracted_json_gives_results_never_an_exception(
    data: dict[str, object], locale: str | None
):
    extra = {"locale": locale} if locale else {}
    results = run(definition(ANY_RULES, {"Doc": EVERY_TYPE}, **extra), ("Doc", data))
    assert len(results) == len(ANY_RULES)


amounts = st.decimals(
    min_value=Decimal("-1e12"), max_value=Decimal("1e12"), places=2, allow_nan=False
)
LOCALES = ["en", "de_DE", "fr_FR", "de_CH", "es"]


@given(amounts, st.sampled_from(LOCALES))
def test_an_amount_written_in_a_locale_reads_back(value: Decimal, locale: str):
    written = format_decimal(value, format="#,##0.00", locale=locale)
    assert Reader(locale).amount(written) == value


IBANS = ["FR1420041010050500013M02606", "DE89370400440532013000", "GB82WEST12345698765432"]


@given(st.sampled_from(IBANS), st.lists(st.booleans(), min_size=40, max_size=40), st.integers(1, 6))
def test_an_iban_ignores_spaces_and_case(value: str, upper: list[bool], every: int):
    mixed = "".join(c.upper() if up else c.lower() for c, up in zip(value, upper, strict=False))
    spaced = " ".join(mixed[i : i + every] for i in range(0, len(mixed), every))
    assert normalise(spaced, "iban", "", Reader()) == iban.compact(value)


words = st.lists(
    st.text(alphabet="abcdeéèçñüABCDE", min_size=1, max_size=8), min_size=1, max_size=4
)


@given(words)
def test_a_name_ignores_word_order_and_is_idempotent(tokens: list[str]):
    reader = Reader()
    shuffled = tokens[::-1]
    once = normalise(" ".join(tokens), "name", "", reader)
    assert once == normalise("  ".join(shuffled), "name", "", reader)
    assert normalise(str(once), "name", "", reader) == once


@given(amounts, amounts)
def test_adding_then_subtracting_is_exact(a: Decimal, b: Decimal):
    defn = definition(
        [
            rule(
                cond(
                    calc("-", calc("+", lit(str(a)), lit(str(b))), lit(str(b))),
                    "==",
                    lit(str(a)),
                    tolerance={},
                )
            )
        ],
        {"Invoice": schema(x="number")},
    )
    assert run(defn, ("Invoice", {}))[0].status == "passed"


@given(amounts, amounts, st.decimals(min_value=0, max_value=100, places=2))
def test_a_tolerance_is_symmetric(a: Decimal, b: Decimal, tol: Decimal):
    def holds(x: Decimal, y: Decimal) -> str:
        number = calc("+", lit(str(x)), lit("0"))  # a literal alone is text
        condition = cond(number, "==", lit(str(y)), tolerance={"abs": str(tol)})
        return run(definition([rule(condition)], {}))[0].status

    assert holds(a, b) == holds(b, a)
    assert holds(a, b) == ("passed" if abs(a - b) <= tol else "failed")
