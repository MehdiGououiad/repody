from typing import Any

import pytest
from helpers import calc, col, cond, definition, field, lit, rule, schema
from pydantic import ValidationError

from repody_rules import describe, operators_for, validate_definition
from repody_rules.model import MAX_AST_DEPTH, MAX_SCHEMA_DEPTH, Rule, Tolerance

DOCS = {
    "Invoice": schema(
        ttc="number",
        name="verbatim-string",
        due="date",
        tags="verbatim-string-list",
        kinds="multi-enum",
        lines={"Label": "verbatim-string", "Unit Price": "number"},
    )
}


def issues(*conditions: dict[str, Any], docs: dict[str, Any] = DOCS, **extra: Any) -> list[str]:
    found = validate_definition(definition([rule(*conditions, **extra)], docs))
    return [issue.message for issue in found]


def agg(**parts: str) -> dict[str, Any]:
    return {"kind": "aggregate", "table": "lines", **parts}


def plus(a: str, b: str) -> dict[str, Any]:
    return {"kind": "arithmetic", "op": "+", "left": field(a), "right": field(b)}


@pytest.mark.parametrize(
    ("condition", "issue"),
    [
        (cond(field(""), "==", lit("1")), "Choose a field on the left."),
        (cond(field("ttc"), "=="), "Enter a value or field on the right."),
        (cond(field("ttc"), "EXISTS"), None),
        (cond(field("ttc"), ">", lit("100")), None),
        (cond(field("due"), ">=", lit("2024-01-01")), None),
        (
            cond(field("name"), ">", lit("A")),
            "> compares numbers or dates; the left side is verbatim-string.",
        ),
        (cond(field("due"), ">=", {"kind": "today"}), None),
        (
            cond(field("ttc"), ">=", {"kind": "today"}),
            "Cannot compare number with date using >=.",
        ),
        (cond(field("ttc"), "==", lit("six")), "'six' is not a number value."),
        (cond(field("due"), ">", lit("banana")), "'banana' is not a date value."),
        (
            cond(field("missing"), "==", lit("1")),
            "Unknown field missing: it is not in the document schemas.",
        ),
        (
            cond(plus("name", "ttc"), "==", lit("1")),
            "Arithmetic needs number fields; name is not a number.",
        ),
        (
            cond({"kind": "arithmetic", "left": field("ttc")}, "==", lit("1")),
            "Choose both fields of the arithmetic.",
        ),
        (
            cond(agg(fn="count_rows_where", table="ttc"), "==", lit("1")),
            "ttc is not an object-array field.",
        ),
        (cond(agg(column="Unit Price"), ">", lit("0")), None),
        (
            cond(agg(column="Label"), ">", lit("0")),
            "Sums need a number column; Label is verbatim-string.",
        ),
        (cond(agg(column="Price"), ">", lit("0")), "Unknown column Price in lines."),
        (cond(agg(), ">", lit("0")), "Choose the column to sum."),
        (cond(agg(table=""), ">", lit("0")), "Choose the table field to aggregate."),
        (
            cond(field("tags"), "==", lit("a")),
            "verbatim-string-list fields are lists: check them with EXISTS or IS_EMPTY.",
        ),
        (
            cond(field("kinds"), "IN", lit("a")),
            "multi-enum fields are lists: check them with EXISTS or IS_EMPTY.",
        ),
        (cond(field("tags"), "EXISTS"), None),
    ],
)
def test_1_0_messages(condition: dict[str, Any], issue: str | None):
    assert issues(condition) == ([issue] if issue else [])


def test_an_empty_rule_and_paths():
    found = validate_definition(definition([rule(), rule(cond(field("x"), "==", lit("1")))], DOCS))
    assert [(i.path, i.code) for i in found] == [
        ("conditions", "no_conditions"),
        ("conditions[0].left", "unknown_field"),
    ]


def test_new_nodes_are_checked():
    rows = {
        "kind": "for_each_row",
        "table": "lines",
        "predicate": cond(col("Unit Price"), ">", lit("0")),
    }
    assert issues(rows) == []
    assert issues({**rows, "table": "ttc"}) == ["ttc is not an object-array field."]
    assert issues({**rows, "predicate": cond(col("Nope"), ">", lit("0"))}) == [
        "Unknown column Nope."
    ]
    assert issues(cond(col("Label"), "EXISTS")) == ["A column is read only inside a row check."]
    assert issues(cond(calc("+", field("ttc"), lit("x")), ">", lit("0"))) == [
        "'x' is not a number."
    ]
    assert issues(cond(calc("+", field("ttc"), field("name")), ">", lit("0"))) == [
        "name is not a number; it is verbatim-string."
    ]
    assert issues(cond({"kind": "abs", "value": field("due")}, ">", lit("0")))
    assert issues(cond({"kind": "round", "value": field("ttc")}, ">", lit("0"))) == []
    diff = {"kind": "date_diff", "start": field("due"), "end": lit("2024-13-01")}
    assert issues(cond(diff, "<=", lit("60"))) == ["'2024-13-01' is not a date."]
    shift = {"kind": "date_shift", "value": field("ttc"), "days": 1}
    assert issues(cond(shift, "<", field("due"))) == ["ttc is not a date; it is number."]
    within = {"kind": "within", "left": field("due"), "right": lit("2024-01-01"), "amount": 3}
    assert issues(within) == []
    agg = {"kind": "agg", "fn": "sum", "table": "lines", "column": "Label"}
    assert issues(cond(agg, ">", lit("0"))) == ["Label is not a number; it is verbatim-string."]
    assert issues(cond({**agg, "column": ""}, ">", lit("0"))) == ["Choose the column."]
    assert issues(cond({**agg, "table": "nope"}, ">", lit("0")))
    where = {**agg, "column": "Unit Price", "where": cond(col("Label"), "==", lit("x"))}
    assert issues(cond(where, ">", lit("0"))) == []
    count = {"kind": "agg", "fn": "count", "table": "lines", "where": cond(col("Zip"), "EXISTS")}
    assert issues(cond(count, ">", lit("0"))) == ["Unknown column Zip."]
    both = {
        "kind": "any",
        "predicates": [cond(field("ttc"), ">", lit("0")), cond(field("x"), "EXISTS")],
    }
    assert issues({"kind": "all", "predicates": [both]}) == [
        "Unknown field x: it is not in the document schemas."
    ]
    text = {"kind": "text_equals", "left": field("name"), "right": lit("a"), "normaliser": "id"}
    assert issues({**text, "scheme": "fr.siren"}) == []
    assert issues({**text, "scheme": "xx.nothing"}) == ["Unknown identifier scheme 'xx.nothing'."]
    assert issues({**text, "scheme": "bad"}) == ["Unknown identifier scheme 'bad'."]
    assert issues({**text, "scheme": "fr.siren", "left": field("")}) == ["Choose a field."]


def test_definition_settings_and_documents():
    good = definition(
        [rule(cond(field("ttc"), "EXISTS"))], DOCS, locale="de-DE", timezone="Europe/Paris"
    )
    assert validate_definition(good) == []
    bad = definition(
        [rule(cond(field("ttc"), "EXISTS"), each="Payslip")],
        DOCS,
        locale="xx",
        timezone="Mars/Base",
    )
    assert [i.code for i in validate_definition(bad)] == [
        "bad_locale",
        "bad_timezone",
        "unknown_document",
    ]


def test_a_bare_name_two_documents_have_must_name_the_document():
    docs = {"Invoice": schema(total="number"), "Receipt": schema(total="number")}
    assert issues(cond(field("total"), "EXISTS"), docs=docs) == [
        "total is in several documents: name the document."
    ]
    assert issues(cond(field("receipt.total"), ">", field("invoice.total")), docs=docs) == []
    # As in 1.0, names resolve against every document, whatever the rule applies to.
    assert issues(cond(field("total"), "EXISTS"), docs=docs, appliesTo=["Receipt"])
    assert issues(cond(field("invoice.total"), "EXISTS"), docs=docs, appliesTo=["Receipt"]) == []


def test_operators_by_type():
    assert operators_for("number")[-2:] == ["EXISTS", "IS_EMPTY"]
    assert ">" in operators_for("date")
    assert ">" not in operators_for("string")
    assert operators_for("object-array") == ["EXISTS", "IS_EMPTY"]


def test_describe_every_node():
    rows = {
        "kind": "for_each_row",
        "table": "lines",
        "predicate": cond(
            calc("-", calc("+", col("balance", "previous"), col("credit")), col("debit")),
            "==",
            col("balance"),
            tolerance={"abs": "0.01"},
        ),
    }
    assert describe(Rule.model_validate(rule(rows))) == (
        "for each row of lines: (previous balance + credit) - debit == balance (± 0.01)"
    )
    parts = Rule.model_validate(
        rule(
            cond(
                {
                    "kind": "round",
                    "value": {"kind": "abs", "value": calc("*", field("net"), lit("0.2"))},
                    "places": 2,
                },
                "==",
                field("vat"),
                tolerance={"rel": "0.005"},
            ),
            cond(
                {"kind": "agg", "fn": "count", "table": "lines", "where": cond(col("x"), "EXISTS")},
                ">",
                lit("0"),
            ),
            cond(
                {"kind": "agg", "fn": "max", "table": "lines", "column": "amount"}, "<", lit("abc")
            ),
            cond(
                {"kind": "date_diff", "unit": "months", "start": field("a"), "end": field("b")},
                "<=",
                lit("2"),
            ),
            cond(
                calc(
                    "+",
                    {"kind": "date_shift", "value": field("d"), "years": 1, "days": -2},
                    lit("1"),
                ),
                "IS_EMPTY",
            ),
            {
                "kind": "any",
                "predicates": [
                    {
                        "kind": "text_equals",
                        "left": field("iban"),
                        "right": field("iban2"),
                        "normaliser": "iban",
                    },
                    {"kind": "within", "left": field("a"), "right": field("b"), "amount": 5},
                ],
            },
            cond(field("x"), "==", None, tolerance={}),
            each="payslip",
        )
    )
    assert describe(parts) == (
        "for each payslip: round(abs(net * 0.2), 2) == vat (± 0.5%) and "
        'count(lines where x EXISTS) > 0 and max(lines.amount) < "abc" and '
        "months from a to b <= 2 and (d + 1 years - 2 days) + 1 IS_EMPTY and "
        "(iban matches iban2 as iban or a within 5 days of b) and x == ? (exact)"
    )


def test_rejects_non_finite_and_oversized_tolerances():
    for bad in ("Infinity", "-Infinity", "NaN", "1e31", "1e-31"):
        with pytest.raises(ValidationError):
            Tolerance.model_validate({"abs": bad})
        with pytest.raises(ValidationError):
            Tolerance.model_validate({"rel": bad})


def test_rejects_mixed_type_ordering_at_validation_time():
    for op in (">", ">=", "<", "<="):
        found = validate_definition(definition([rule(cond(field("due"), op, field("ttc")))], DOCS))
        assert [(i.code, i.path) for i in found] == [("type_mismatch", "conditions[0]")]
    # Same type family remains valid
    assert issues(cond(field("due"), ">=", field("due"))) == []


def test_rejects_nested_row_checks_and_deep_ast_or_schema():
    inner_agg = {"kind": "agg", "fn": "count", "table": "lines"}
    nested_for_each = {
        "kind": "for_each_row",
        "table": "lines",
        "predicate": {
            "kind": "for_each_row",
            "table": "lines",
            "predicate": cond(col("amount"), ">", lit("0")),
        },
    }
    nested_agg_in_for_each = {
        "kind": "for_each_row",
        "table": "lines",
        "predicate": cond(inner_agg, ">", lit("0")),
    }
    nested_agg_where = cond(
        {"kind": "agg", "fn": "count", "table": "lines", "where": cond(inner_agg, ">", lit("0"))},
        ">",
        lit("0"),
    )
    for pred in (nested_for_each, nested_agg_in_for_each, nested_agg_where):
        codes = [i.code for i in validate_definition(definition([rule(pred)], DOCS))]
        assert "nested_row_check" in codes

    # Deep predicate AST -> too_deep (and describe caps cleanly)
    deep_pred: dict[str, Any] = cond(field("ttc"), ">", lit("0"))
    for _ in range(MAX_AST_DEPTH + 2):
        deep_pred = {"kind": "all", "predicates": [deep_pred]}
    found = validate_definition(definition([rule(deep_pred)], DOCS))
    assert any(i.code == "too_deep" for i in found)
    assert "…" in describe(Rule.model_validate(rule(deep_pred)))

    # Deep value AST -> too_deep
    deep_val: dict[str, Any] = field("ttc")
    for _ in range(MAX_AST_DEPTH + 2):
        deep_val = {"kind": "abs", "value": deep_val}
    found_val = validate_definition(definition([rule(cond(deep_val, ">", lit("0")))], DOCS))
    assert any(i.code == "too_deep" for i in found_val)

    # Deep schema -> too_deep
    leaf: dict[str, Any] = {"name": "x", "templateType": "string"}
    for _ in range(MAX_SCHEMA_DEPTH + 1):
        leaf = {"name": "wrap", "templateType": "object", "children": [leaf]}
    found_schema = validate_definition(definition([], {"Invoice": [leaf]}))
    assert [(i.code, i.path) for i in found_schema] == [("too_deep", "documents[0].schema")]


def test_accepts_datetime_literals_in_within_and_datediff():
    within = {
        "kind": "within",
        "left": field("due"),
        "right": lit("2024-01-15T10:30:00Z"),
        "amount": 30,
        "unit": "days",
    }
    diff = {
        "kind": "date_diff",
        "unit": "days",
        "start": lit("2024-01-15T10:30:00Z"),
        "end": field("due"),
    }
    assert issues(within, cond(diff, ">", lit("0"))) == []
    assert any(
        i.code == "bad_literal"
        for i in validate_definition(
            definition([rule({**within, "right": lit("not-a-date")})], DOCS)
        )
    )


def test_an_account_typed_in_a_rule_must_have_valid_check_digits():
    def codes(account: str) -> list[str]:
        node = {"kind": "text_equals", "left": field("name"), "right": lit(account)}
        found = validate_definition(definition([rule({**node, "normaliser": "iban"})], DOCS))
        return [issue.code for issue in found]

    assert codes("011 519 0000012050005349 21") == []
    assert codes("011 519 0000012050005349 22") == ["bad_literal"]


def test_rejects_date_vs_time_equality_trailing_commas_and_unknown_applies_to():
    from repody_rules import catalog

    docs = {
        "Invoice": [
            {"name": "issued", "templateType": "date"},
            {"name": "clock", "templateType": "time"},
            {"name": "amount", "templateType": "number"},
        ]
    }
    for op in ("==", "!="):
        found = validate_definition(
            definition([rule(cond(field("issued"), op, field("clock")))], docs)
        )
        assert [(i.code, i.path) for i in found] == [("type_mismatch", "conditions[0]")]

    # Trailing comma in IN/NOT_IN literal does not trigger false bad_literal
    assert (
        validate_definition(definition([rule(cond(field("amount"), "IN", lit("10, 20,")))], docs))
        == []
    )
    # Unknown applies_to document id is flagged
    bad_applies = validate_definition(
        definition([rule(cond(field("amount"), ">", lit("0")), appliesTo=["missing-doc"])], docs)
    )
    assert [(i.code, i.path) for i in bad_applies] == [("unknown_document", "appliesTo")]

    cat = catalog().model_dump(by_alias=True)
    assert cat["defaultType"] == "verbatim-string"
    assert cat["tableType"] == "object-array"
    assert "number" in cat["operatorsByType"]
