from typing import Any

import pytest
from helpers import calc, col, cond, definition, field, lit, rule, run, schema

from repody_rules import RULES_ENGINE_VERSION
from repody_rules.model import RuleResult

INVOICE = schema(
    net="number",
    vat="number",
    total="number",
    zero="number",
    issued="date",
    due="date",
    at="date-time",
    seen="date-time",
    opens="time",
    iban="iban",
    name="string",
    city="string",
    lines={"label": "string", "amount": "number"},
)
DATA: dict[str, Any] = {
    "net": 100,
    "vat": 20,
    "total": 120.01,
    "zero": 0,
    "issued": "2024-01-31",
    "due": "2024-03-30",
    "at": "2024-01-02T10:00:00",
    "seen": "2024-01-02T11:00:00+01:00",
    "opens": "09:00:00",
    "iban": "fr14 2004 1010 0505 0001 3m02 606",
    "name": "Dr. José García",
    "city": "Paris",
    "lines": [
        {"label": "Card", "amount": 10.5},
        {"label": "Transfer", "amount": -4},
        {"label": "Card fee", "amount": None},
    ],
}


def check(
    *conditions: dict[str, Any], data: dict[str, Any] | None = None, **extra: Any
) -> RuleResult:
    defn = definition([rule(*conditions)], {"Invoice": INVOICE}, **extra)
    return run(defn, ("Invoice", {**DATA, **(data or {})}))[0]


def status(*conditions: dict[str, Any], **kwargs: Any) -> str:
    return check(*conditions, **kwargs).status


def test_version_is_exposed():
    assert RULES_ENGINE_VERSION.count(".") == 2


def test_tolerance_is_explicit():
    sums = calc("+", field("net"), field("vat"))
    assert status(cond(sums, "==", field("total"))) == "failed"
    assert status(cond(sums, "==", field("total"), tolerance={"abs": "0.01"})) == "passed"
    assert status(cond(sums, "==", field("total"), tolerance={"rel": "0.0001"})) == "passed"
    assert status(cond(sums, "<", field("total"), tolerance={"abs": "0.01"})) == "failed"
    assert status(cond(sums, ">=", field("total"), tolerance={"abs": "0.01"})) == "passed"
    assert status(cond(sums, "!=", field("total"))) == "passed"
    result = check(cond(sums, "==", field("total"), tolerance={"abs": "0.001"}))
    assert result.evaluated.model_dump() == {
        "left": "120",
        "right": "120.01",
        "tolerance": "± 0.001",
    }
    defn = definition(
        [rule(cond(sums, "==", field("total")), tolerance={"abs": "0.05"})], {"Invoice": INVOICE}
    )
    assert run(defn, ("Invoice", DATA))[0].status == "passed"


def test_ordering_is_exact_unless_a_tolerance_is_set():
    big = {"net": 10000000.01, "vat": 10000000}
    assert status(cond(field("net"), ">", field("vat")), data=big) == "passed"
    # == keeps 1.0's relative 1e-9: at ten million that is 0.01.
    assert status(cond(field("net"), "==", field("vat")), data=big) == "passed"
    tolerant = cond(field("net"), ">", field("vat"), tolerance={"abs": "0.05"})
    assert status(tolerant, data=big) == "failed"
    shown = check(cond(field("net"), "==", field("vat"))).evaluated.tolerance
    assert shown == "± 0.000000001 or ± 0.0000001%"


def test_decimal_arithmetic():
    assert status(cond(calc("+", lit("0.1"), lit("0.2")), ">", lit("0.3"))) == "failed"
    assert status(cond(calc("/", lit("10"), lit("3")), "==", lit("3.333333333"))) == "passed"
    assert status(cond(calc("*", field("net"), lit("0.20")), "==", field("vat"))) == "passed"
    rounded = {"kind": "round", "value": lit("2.345"), "places": 2}
    assert status(cond(rounded, "==", lit("2.34"))) == "passed"
    assert status(cond({**rounded, "mode": "ROUND_HALF_UP"}, "==", lit("2.35"))) == "passed"
    assert status(cond({"kind": "abs", "value": lit("-4")}, "==", lit("4"))) == "passed"
    divided = check(cond(calc("/", field("net"), field("zero")), ">", lit("1")))
    assert (divided.status, divided.message_key) == ("error", "rules.division_by_zero")
    huge = check(cond(calc("*", lit("1e999999"), lit("1e999999")), ">", lit("1")))
    assert huge.message_key == "rules.overflow"
    assert check(cond(calc("+", field("net"), field("city")), ">", lit("1"))).status == "error"
    assert check(cond(field("net"), "==", lit("x"))).message_key == "rules.bad_literal"
    long = {"kind": "round", "value": lit("1e40"), "places": 2}
    assert check(cond(long, ">", lit("0"))).message_key == "rules.overflow"


def test_table_aggregates():
    def agg(fn: str, **extra: Any) -> dict[str, Any]:
        return {"kind": "agg", "fn": fn, "table": "lines", "column": "amount", **extra}

    assert status(cond(agg("sum"), "==", lit("6.5"))) == "passed"
    assert status(cond(agg("min"), "==", lit("-4"))) == "passed"
    assert status(cond(agg("max"), "==", lit("10.5"))) == "passed"
    assert status(cond(agg("count"), "==", lit("3"))) == "passed"
    cards = cond(col("label"), "IN", lit("card, card fee"))
    assert status(cond(agg("count", where=cards), "==", lit("2"))) == "passed"
    assert status(cond(agg("sum", where=cards), "==", lit("10.5"))) == "passed"
    none = cond(col("label"), "==", lit("nothing"))
    assert status(cond(agg("max", where=none), "==", lit("0"))) == "skipped"
    broken = cond(col("amount"), ">", lit("x"))
    assert status(cond(agg("count", where=broken), "==", lit("0"))) == "error"
    text = {"lines": [{"label": "a", "amount": "n/a"}]}
    assert status(cond(agg("sum"), "==", lit("0")), data=text) == "passed"
    assert status(cond(agg("sum"), "==", lit("0")), data={"lines": "none"}) == "skipped"
    assert status(cond(col("amount"), "EXISTS")) == "error"


def test_dates():
    def diff(unit: str, start: str = "issued", end: str = "due") -> dict[str, Any]:
        return {"kind": "date_diff", "unit": unit, "start": field(start), "end": field(end)}

    assert status(cond(diff("days"), "==", lit("59"))) == "passed"
    assert status(cond(diff("days", "due", "issued"), "==", lit("-59"))) == "passed"
    assert status(cond(diff("months"), "==", lit("1"))) == "passed"  # 31 Jan to 30 Mar
    assert status(cond(diff("years"), "==", lit("0"))) == "passed"
    shifted = {"kind": "date_shift", "value": field("issued"), "months": 1}
    assert status(cond(shifted, "==", lit("2024-02-29"))) == "passed"  # the month's last day
    years = {"kind": "date_shift", "value": field("issued"), "years": -1, "days": 1}
    assert status(cond(years, "==", lit("2023-02-01"))) == "passed"
    far = {"kind": "date_shift", "value": field("issued"), "years": 9000}
    assert status(cond(far, ">", field("due"))) == "error"
    assert status(cond({**far, "value": field("net")}, ">", field("due"))) == "error"
    within = {
        "kind": "within",
        "left": field("due"),
        "right": field("issued"),
        "amount": 2,
        "unit": "months",
    }
    assert status(within) == "passed"
    assert status({**within, "amount": 59, "unit": "days"}) == "passed"
    assert status({**within, "amount": 58, "unit": "days"}) == "failed"


def test_today_is_the_day_the_documents_were_received():
    today = {"kind": "today"}
    result = check(cond(field("due"), ">=", today))
    assert (result.status, result.expression) == ("passed", "due >= today")
    assert (result.evaluated.left, result.evaluated.right) == ("2024-03-30", "2024-03-30")
    # 23:30 UTC is already the next day in Paris.
    assert status(cond(field("due"), ">=", today), timezone="Europe/Paris") == "failed"
    three_months_ago = {"kind": "date_shift", "value": today, "months": -3}
    assert status(cond(field("issued"), ">=", three_months_ago)) == "passed"
    age = {"kind": "date_diff", "unit": "days", "start": field("issued"), "end": today}
    assert check(cond(age, "<=", lit("30"))).evaluated.left == "59"


def test_naive_and_aware_date_times_compare_safely():
    # 10:00 written without an offset is 10:00 UTC; 11:00+01:00 is the same instant.
    assert status(cond(field("at"), "==", field("seen"))) == "passed"
    # In Paris, 10:00 is 09:00 UTC: an hour before.
    assert status(cond(field("at"), "==", field("seen")), timezone="Europe/Paris") == "failed"
    assert status(cond(field("at"), "<", field("seen")), timezone="Europe/Paris") == "passed"
    # A date-time compared with a date is its day.
    assert (
        status(cond(field("at"), "==", field("issued")), data={"issued": "2024-01-02"}) == "passed"
    )
    assert status(cond(field("opens"), "<", lit("10:00:00+02:00"))) == "passed"
    assert status(cond(field("opens"), "<", field("issued"))) == "error"
    stamps = {"opens": "09:00:00+00:00"}
    assert status(cond(field("opens"), "<", lit("10:00:00+02:00")), data=stamps) == "failed"


@pytest.mark.parametrize(
    ("normaliser", "left", "right", "expected"),
    [
        ("iban", "FR1420041010050500013M02606", "fr14 2004 1010 0505 0001 3m02 606", "passed"),
        ("iban", "FR1420041010050500013M02607", "x", "error"),
        (
            "iban",
            "MA64011519000001205000534921",
            "MA64 0115 1900 0001 2050 0053 4921",
            "passed",
        ),
        ("iban", "MA64011519000001205000534922", "x", "error"),
        ("iban", "011 519 0000012050005349 21", "MA64011519000001205000534921", "passed"),
        ("iban", "011519000001205000534921", "011 519 0000 0120 5000 5349 21", "passed"),
        ("iban", "011519000001205000534922", "MA64011519000001205000534921", "error"),
        ("bic", "deutdeff", "DEUTDEFF", "passed"),
        ("vat", "FR 40 303 265 045", "fr40303265045", "passed"),
        ("name", "Dr. José  GARCÍA", "garcia jose", "passed"),
        ("name", "Jose Garcia", "Joseph Garcia", "failed"),
        ("text", "ACME  sarl", "Acme SARL", "passed"),
        ("amount", "1.250,00 €", "1250", "passed"),
        ("amount", "abc", "1", "error"),
        ("date", "03/04/2024", "2024-04-03", "passed"),
        ("date", "31/02/2024", "2024-02-28", "error"),
    ],
)
def test_text_equals(normaliser: str, left: str, right: str, expected: str):
    node = {"kind": "text_equals", "left": lit(left), "right": lit(right), "normaliser": normaliser}
    assert status(node, locale="de-DE" if normaliser == "amount" else "fr") == expected


def test_text_equals_reads_raw_fields_and_ids():
    same = {
        "kind": "text_equals",
        "left": field("iban"),
        "right": lit("FR14 2004 1010 0505 0001 3M02 606"),
        "normaliser": "iban",
    }
    assert status(same) == "passed"
    siren = {
        "kind": "text_equals",
        "left": lit("732 829 320"),
        "right": lit("732829320"),
        "normaliser": "id",
        "scheme": "fr.siren",
    }
    assert status(siren) == "passed"
    amounts = {
        "kind": "text_equals",
        "left": field("net"),
        "right": lit("100.00"),
        "normaliser": "amount",
    }
    assert status(amounts) == "passed"
    dates = {
        "kind": "text_equals",
        "left": field("at"),
        "right": lit("02/01/2024"),
        "normaliser": "date",
    }
    assert status(dates) == "passed"
    assert status({**dates, "left": field("lines")}) == "error"
    rows = {
        "kind": "for_each_row",
        "table": "lines",
        "predicate": {**amounts, "left": col("amount")},
    }
    assert check(rows).rows == [0, 1]
    assert status({**amounts, "left": field("vat")}, data={"vat": None}) == "skipped"


def test_a_locale_parses_numbers_and_dates_written_as_text():
    text = {"net": "1.250,00", "issued": "15.01.2024"}
    assert status(cond(field("net"), "==", lit("1250")), data=text) == "skipped"  # 1.0: missing
    assert status(cond(field("net"), "==", lit("1250")), data=text, locale="de-DE") == "passed"
    assert (
        status(cond(field("issued"), "==", lit("2024-01-15")), data=text, locale="de-DE")
        == "passed"
    )
    wrong = check(cond(field("net"), ">", lit("0")), data={"net": "1.250,00"}, locale="en")
    assert (wrong.status, wrong.message_key, wrong.params) == (
        "error",
        "rules.unparseable",
        {"field": "net", "value": "1.250,00"},
    )
    assert (
        status(cond(field("net"), ">", lit("0")), data={"net": "1 250,5"}, locale="fr") == "passed"
    )


def test_all_and_any():
    yes, no = cond(field("net"), "==", lit("100")), cond(field("net"), "==", lit("1"))
    missing = cond(field("net"), "==", lit("1"))
    assert status({"kind": "any", "predicates": [no, yes]}) == "passed"
    assert status({"kind": "any", "predicates": [no, no]}) == "failed"
    assert status({"kind": "any", "predicates": [no, missing]}, data={"net": None}) == "skipped"
    assert status({"kind": "all", "predicates": [yes, no]}) == "failed"


def test_running_balance_reports_each_failing_row():
    statement = schema(lines={"credit": "number", "debit": "number", "balance": "number"})
    balance = cond(
        calc("-", calc("+", col("balance", "previous"), col("credit")), col("debit")),
        "==",
        col("balance"),
        tolerance={"abs": "0.01"},
    )
    defn = definition(
        [rule({"kind": "for_each_row", "table": "lines", "predicate": balance})],
        {"Statement": statement},
    )
    lines = [
        {"credit": 0, "debit": 0, "balance": 100},
        {"credit": 50, "debit": 0, "balance": 150},
        {"credit": 0, "debit": 30, "balance": 125},  # should be 120
        {"credit": 0, "debit": 5, "balance": 120.005},
        {"credit": 10, "debit": 0, "balance": 999},
    ]
    [result] = run(defn, ("Statement", {"lines": lines}))
    assert (result.status, result.rows, result.message_key) == (
        "failed",
        [2, 4],
        "rules.rows_failed",
    )
    assert result.params == {"table": "lines", "count": 2}
    [ok] = run(defn, ("Statement", {"lines": lines[:2]}))
    assert (ok.status, ok.rows) == ("passed", None)


PAYSLIP = schema(net="number", employer="string")
BANK = schema(salary="number")


def test_each_document_of_a_type_is_checked():
    each = rule(cond(field("payslip.net"), ">", lit("1000")), scope="cross", each="Payslip")
    defn = definition([each], {"Payslip": PAYSLIP, "Bank": BANK})
    slips = [("Payslip", {"net": 2000}), ("Payslip", {"net": 900})]
    [result] = run(defn, *slips)
    assert (result.status, result.params["documents"]) == ("failed", ["d1"])
    [result] = run(defn, ("Bank", {"salary": 1}))
    assert (result.status, result.message_key) == ("skipped", "rules.missing_document")
    # An intra-document rule is checked on each document of its type, without `each`.
    intra = definition([rule(cond(field("net"), ">", lit("1000")))], {"Payslip": PAYSLIP})
    assert run(intra, *slips)[0].status == "failed"
    assert run(intra, slips[0], ("Payslip", {"net": 3000}))[0].status == "passed"


def test_two_documents_of_one_type_are_never_read_as_one():
    cross = rule(cond(field("payslip.net"), "==", field("bank.salary")), scope="cross")
    defn = definition([cross], {"Payslip": PAYSLIP, "Bank": BANK})
    [result] = run(defn, ("Payslip", {"net": 1}), ("Payslip", {"net": 2}), ("Bank", {"salary": 2}))
    assert (result.status, result.message_key) == ("error", "rules.ambiguous_document")
    assert result.params == {"document_type": "payslip", "count": 2}
    [missing] = run(defn, ("Bank", {"salary": 2}))
    assert (missing.status, missing.message_key) == ("skipped", "rules.missing_document")


def test_result_shape():
    defn = definition(
        [rule(cond(field("net"), ">", lit("500")), severity="flag", version=3)],
        {"Invoice": INVOICE},
    )
    [result] = run(defn, ("Invoice", {"net": 100, "city": {"nested": True}}))
    assert result.model_dump() == {
        "ruleId": "r",
        "ruleVersion": 3,
        "status": "failed",
        "action": "flag",
        "expression": "net > 500",
        "evaluated": {"left": "100", "right": "500", "tolerance": None},  # ordering is exact
        "fields": ["net"],
        "rows": None,
        "messageKey": "rules.failed",
        "params": {"condition": "c"},
    }
    broken = definition([rule(cond(field("net"), "EXISTS"))], {"Invoice": INVOICE}, locale="xx")
    assert run(broken, ("Invoice", {}))[0].message_key == "rules.bad_definition"


def test_values_of_other_shapes():
    nested = schema(address="object")
    nested[0]["children"] = schema(city="string")
    defn = definition([rule(cond(field("address.city"), "==", lit("paris")))], {"Invoice": nested})
    assert run(defn, ("Invoice", {"address": {"City": "Paris"}}))[0].status == "passed"
    assert status(cond(field("city"), "==", field("net"))) == "failed"  # 1.0: not equal
    assert status(cond(field("net"), ">", field("city"))) == "error"
    assert status(cond(field("net"), "IN", field("vat"))) == "error"
    assert status(cond(field("net"), "IN", lit("1, 100"))) == "passed"
    assert status(cond(field("net"), "IN", lit("x"))) == "error"
    assert status(cond(field("city"), ">", lit("A"))) == "passed"  # 1.0 compared text so
    assert status(cond(field("net"), "IS_EMPTY"), data={"net": True}) == "passed"
    assert status(cond(field("nope"), "EXISTS")) == "skipped"
    assert status(cond(field("net"), "==")) == "skipped"
    assert status(cond(lit("true"), "==", lit("true"))) == "passed"
    payslip = definition([rule(cond(field("payslip.net"), "EXISTS"))], {"Payslip": PAYSLIP})
    two = run(payslip, ("Payslip", {"net": 1}), ("Payslip", {"net": None}))
    assert two[0].status == "failed"


def test_hardening_guards_and_edge_cases():
    # Reject huge literal exponents early, while formatting representable huge decimals concisely
    absurd = check(cond(field("net"), ">", lit("1e500000000")))
    assert (absurd.status, absurd.message_key) == ("error", "rules.bad_literal")
    large = check(cond(field("net"), "<", lit("1e999999")))
    assert large.status == "passed"
    assert large.evaluated.right == "1E+999999"

    # Deep AST aborts with rules.too_deep instead of RecursionError
    deep_val: dict[str, Any] = field("net")
    for _ in range(15):
        deep_val = {"kind": "abs", "value": deep_val}
    deep_res = check(cond(deep_val, ">", lit("0")))
    assert (deep_res.status, deep_res.message_key) == ("error", "rules.too_deep")

    # Nested row checks fail cleanly at evaluation time
    inner_agg = {"kind": "agg", "fn": "count", "table": "lines"}
    nested = {
        "kind": "for_each_row",
        "table": "lines",
        "predicate": cond(inner_agg, ">", lit("0")),
    }
    nested_res = check(nested)
    assert (nested_res.status, nested_res.message_key) == ("error", "rules.nested_row_check")

    # Excessive table rows abort with rules.too_many_rows
    many_rows = {"lines": [{"label": "x", "amount": 1}] * 10_001}
    rows_res = check(cond(inner_agg, ">", lit("0")), data=many_rows)
    assert (rows_res.status, rows_res.message_key) == ("error", "rules.too_many_rows")


def test_amount_date_and_id_edge_cases():
    # Unicode minus and accounting parentheses in amount fields / normaliser
    assert (
        status(
            cond(field("net"), "==", lit("-1250")), data={"net": "\u22121 250,00 €"}, locale="fr"
        )
        == "passed"
    )
    assert (
        status(cond(field("net"), "==", lit("-1250")), data={"net": "(1,250.00)"}, locale="en")
        == "passed"
    )
    assert (
        status(cond(field("net"), "==", lit("-1250")), data={"net": "($1,250.00)"}, locale="en")
        == "passed"
    )
    assert (
        status(cond(field("net"), "==", lit("0")), data={"net": "(\u2212100)"}, locale="en")
        == "error"
    )
    assert (
        status(cond(field("net"), "==", lit("0")), data={"net": "Invoice #12345"}, locale="en")
        == "error"
    )
    assert (
        status(cond(field("net"), "==", lit("0")), data={"net": "100abc200"}, locale="en")
        == "error"
    )

    # DateShift accepts literal date & datetime, and Within/DateDiff accept datetime literals
    shift_date = {"kind": "date_shift", "value": lit("2024-01-31"), "months": 1}
    shift_dt = {"kind": "date_shift", "value": lit("2024-01-31T10:00:00Z"), "days": 2}
    assert status(cond(shift_date, "==", lit("2024-02-29"))) == "passed"
    assert status(cond(shift_dt, "==", lit("2024-02-02"))) == "passed"
    within_dt = {
        "kind": "within",
        "left": field("due"),
        "right": lit("2024-03-01T12:00:00Z"),
        "amount": 30,
        "unit": "days",
    }
    assert status(within_dt) == "passed"

    # Reader.date converts aware timestamps into definition timezone's local date
    assert (
        status(
            cond(field("issued"), "==", lit("2024-01-03")),
            data={"issued": "2024-01-02T23:30:00+00:00"},
            locale="en",
            timezone="Europe/Paris",
        )
        == "passed"
    )

    # TextEquals(amount) accepts Calc expressions, bool is rejected by normalise, and global ID schemes cache cleanly
    calc_eq = {
        "kind": "text_equals",
        "left": calc("+", field("net"), field("vat")),
        "right": lit("120.00"),
        "normaliser": "amount",
    }
    assert status(calc_eq) == "passed"
    bool_eq = {
        "kind": "text_equals",
        "left": field("name"),
        "right": lit("true"),
        "normaliser": "text",
    }
    assert status(bool_eq, data={"name": True}) == "error"
    lei_eq = {
        "kind": "text_equals",
        "left": lit("7LTWFZYICNSX8D621K86"),
        "right": lit("7ltwfzyicnsx8d621k86"),
        "normaliser": "id",
        "scheme": "lei",
    }
    assert status(lei_eq) == "passed"


def test_missing_vs_zero_rounding_cross_doc_versions_and_reason_keys():
    from pydantic import ValidationError

    from repody_rules import Definition

    # Zero is a concrete value; missing/None is skipped and never coerced to zero.
    assert status(cond(field("zero"), "==", lit("0"))) == "passed"
    assert status(cond(field("zero"), ">", lit("0"))) == "failed"
    missing_res = check(cond(field("zero"), "==", lit("0")), data={"zero": None})
    assert missing_res.status == "skipped"
    assert missing_res.message_key
    assert missing_res.message_key.startswith("rules.")

    # Decimal rounding modes behave deterministically on positive and negative half-cents.
    neg_even = {"kind": "round", "value": lit("-2.345"), "places": 2}
    neg_up = {**neg_even, "mode": "ROUND_HALF_UP"}
    assert status(cond(neg_even, "==", lit("-2.34"))) == "passed"
    assert status(cond(neg_up, "==", lit("-2.35"))) == "passed"

    # Cross-document mapping passes on match, fails on mismatch, skips when counterpart is absent.
    schemas = {"Invoice": schema(total="number"), "Bank": schema(amount="number")}
    cross = rule(
        cond(field("Invoice.total"), "==", field("Bank.amount"), tolerance={"abs": "0.01"}),
        scope="cross",
        appliesTo=[],
    )
    cross_def = definition([cross], schemas)
    assert (
        run(cross_def, ("Invoice", {"total": 500.00}), ("Bank", {"amount": 500.01}))[0].status
        == "passed"
    )
    assert (
        run(cross_def, ("Invoice", {"total": 500.00}), ("Bank", {"amount": 490.00}))[0].status
        == "failed"
    )
    skipped_cross = run(cross_def, ("Invoice", {"total": 500.00}))[0]
    assert skipped_cross.status == "skipped"
    assert skipped_cross.message_key
    assert skipped_cross.message_key.startswith("rules.")

    # Unsupported rule versions fail validation instead of silently running with unknown semantics.
    with pytest.raises(ValidationError):
        Definition.model_validate(
            {
                "rules": [
                    {
                        "id": "r-bad-ver",
                        "name": "Future rule",
                        "scope": "single",
                        "appliesTo": ["Invoice"],
                        "severity": "flag",
                        "version": 99,
                        "conditions": [cond(field("total"), ">", lit("0"))],
                    }
                ]
            }
        )


def test_moroccan_rib_and_ice_validation():
    from repody_rules.values import id_validator

    # Valid 24-digit Moroccan RIB (Bank Al-Maghrib mod-97 check key):
    prefix = "0077800001234567890123"
    key = 97 - ((int(prefix) * 100) % 97)
    valid_rib = f"{prefix}{key:02d}"
    spaced_rib = f"{valid_rib[:3]} {valid_rib[3:6]} {valid_rib[6:22]} {valid_rib[22:]}"

    rib_validate = id_validator("ma.rib")
    assert rib_validate(spaced_rib) == valid_rib
    bad_rib = f"{prefix}{(key % 97) + 1:02d}"
    with pytest.raises(ValueError, match="check key"):
        rib_validate(bad_rib)
    with pytest.raises(ValueError, match="24 digits"):
        rib_validate("007780000123")

    # Moroccan 15-digit ICE via python-stdnum (mod 97 == 0):
    ice_validate = id_validator("ma.ice")
    ice_base = 1526789000000
    rem = ice_base % 97
    valid_ice = f"{ice_base + ((97 - rem) % 97):015d}"
    assert ice_validate(valid_ice) == valid_ice
    bad_ice = f"{valid_ice[:-1]}{(int(valid_ice[-1]) + 1) % 10}"
    with pytest.raises(ValueError, match="checksum"):
        ice_validate(bad_ice)
