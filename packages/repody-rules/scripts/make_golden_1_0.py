"""Record what 1.0's engine (backend/src/repody/rules) returns for representative rules,
in ../tests/golden_1_0.json. From the repository root, then format that file (oxfmt):

    PYTHONPATH=backend/src uv run python packages/repody-rules/scripts/make_golden_1_0.py
"""

import json
from collections import Counter
from pathlib import Path

from repody.rules.evaluate import SchemaTypes, evaluate_rules, rule_issues
from repody.schemas.catalog import TABLE_TYPE, field_key
from repody.schemas.workflow import WorkflowDefinition

PURCHASE_ORDER = "Purchase Order"
BANK_STATEMENT = "Bank Statement"
UNIT_PRICE = "Unit Price"
CITY = "address.city"
OUT = Path(__file__).resolve().parent.parent / "tests" / "golden_1_0.json"


def leaves(fields, prefix=""):
    for f in fields:
        if not f.name:
            continue
        key = f"{prefix}{f.name}"
        if f.template_type == "object" and f.children:
            yield from leaves(f.children, f"{key}.")
        else:
            yield key, f


def schema_types(definition):  # app.workflows.schema_types, without the app's imports
    fields, columns, documents_with = {}, {}, Counter()
    for doc in definition.documents:
        for key, f in leaves(doc.schema_fields):
            documents_with[field_key(key)] += 1
            for name in (field_key(key), field_key(f"{doc.document_type}.{key}")):
                fields.setdefault(name, f.template_type)
                if f.template_type == TABLE_TYPE:
                    columns.setdefault(
                        name, {field_key(c.name): c.template_type for c in f.children}
                    )
    for name, count in documents_with.items():
        if count > 1:
            fields.pop(name, None)
            columns.pop(name, None)
    return SchemaTypes(fields=fields, columns=columns)


def f(name, kind="number", children=None):
    return {"name": name, "templateType": kind, "children": children or []}


DEFINITION = {
    "documents": [
        {
            "id": "inv",
            "documentType": "Invoice",
            "schema": [
                f("subtotal"),
                f("tax"),
                f("total"),
                f("quantity", "integer"),
                f("unit_price"),
                f("parts"),
                f("currency", "currency"),
                f("vendor", "verbatim-string"),
                f("legal_name", "string"),
                f("po_number", "verbatim-string"),
                f("notes", "string"),
                f("paid", "boolean"),
                f("issue_date", "date"),
                f("due_date", "date"),
                f("issued_at", "date-time"),
                f("tags", "verbatim-string-list"),
                f("address", "object", [f("city", "string"), f("zip", "string")]),
            ],
        },
        {
            "id": "po",
            "documentType": PURCHASE_ORDER,
            "schema": [f("approved_total"), f("vendor_name", "verbatim-string")],
        },
        {
            "id": "bs",
            "documentType": BANK_STATEMENT,
            "schema": [
                f("lines", "object-array", [f("Label", "verbatim-string"), f(UNIT_PRICE)]),
                f("closing"),
            ],
        },
    ]
}


def field(name):
    return {"kind": "field", "field": name}


def lit(value):
    return {"kind": "literal", "value": value}


def arith(op, a, b):
    return {"kind": "arithmetic", "op": op, "left": field(a), "right": field(b)}


def agg(fn, column="", filter_column="", contains=""):
    return {
        "kind": "aggregate",
        "fn": fn,
        "table": "lines",
        "column": column,
        "filterColumn": filter_column,
        "filterContains": contains,
    }


def cond(cid, left, op, right=None):
    return {"id": cid, "left": left, "operator": op, "right": right}


def rule(rid, conditions, applies=("inv",), scope="intra", severity="reject"):
    return {
        "id": rid,
        "name": rid,
        "scope": scope,
        "appliesTo": list(applies),
        "severity": severity,
        "conditions": conditions,
    }


RULES = [
    rule("math", [cond("c", arith("+", "subtotal", "tax"), "==", field("total"))]),
    rule("mul", [cond("c", arith("*", "quantity", "unit_price"), "==", field("subtotal"))]),
    rule("div", [cond("c", arith("/", "total", "quantity"), "==", lit("33.3333333333"))]),
    rule("div-third", [cond("c", arith("/", "subtotal", "parts"), "==", lit("33.3333333333"))]),
    rule("order-exact", [cond("c", arith("+", "subtotal", "tax"), ">", lit("119.99999999"))]),
    rule("text-vs-number", [cond("c", field("vendor"), "==", field("total"))]),
    rule("text-ne-number", [cond("c", field("vendor"), "!=", field("total"))]),
    rule("other-doc", [cond("c", field("purchase order.approved_total"), ">", lit("0"))]),
    rule("minus", [cond("c", arith("-", "total", "tax"), ">=", lit("100"))]),
    rule(
        "range",
        [cond("a", field("total"), ">", lit("0")), cond("b", field("total"), "<=", lit("10000"))],
    ),
    rule("in", [cond("c", field("currency"), "IN", lit("EUR, MAD"))]),
    rule("not-in", [cond("c", field("currency"), "NOT_IN", lit("USD"))]),
    rule("in-one", [cond("c", field("total"), "IN", lit("120"))]),
    rule("text", [cond("c", field("vendor"), "==", lit("acme  sarl"))]),
    rule("text-ne", [cond("c", field("vendor"), "!=", field("legal_name"))]),
    rule("in-field", [cond("c", field("vendor"), "IN", field("legal_name"))]),
    rule("exists", [cond("c", field("po_number"), "EXISTS")]),
    rule("empty", [cond("c", field("notes"), "IS_EMPTY")]),
    rule("list-exists", [cond("c", field("tags"), "EXISTS")]),
    rule("bool", [cond("c", field("paid"), "==", lit("true"))]),
    rule("dates", [cond("c", field("due_date"), ">", field("issue_date"))]),
    rule("date-lit", [cond("c", field("issue_date"), ">=", lit("2024-01-01"))]),
    rule("datetime", [cond("c", field("issued_at"), "<", lit("2024-01-02T06:00:00Z"))]),
    rule("nested", [cond("c", field(CITY), "==", lit("Paris"))]),
    rule("prefixed", [cond("c", field("Invoice.total"), "==", lit("120"))]),
    rule(
        "cross",
        [cond("c", field("invoice.total"), "==", field("purchase order.approved_total"))],
        applies=("inv", "po"),
        scope="cross",
    ),
    rule(
        "cross-text",
        [cond("c", field("invoice.vendor"), "==", field("purchase order.vendor_name"))],
        applies=("inv", "po"),
        scope="cross",
        severity="flag",
    ),
    rule(
        "cross-bank",
        [cond("c", field("closing"), "==", field("total"))],
        applies=("inv", "bs"),
        scope="cross",
    ),
    rule("sum", [cond("c", agg("sum_rows", UNIT_PRICE), "==", lit("94"))], applies=("bs",)),
    rule(
        "sum-where",
        [cond("c", agg("sum_rows_where", UNIT_PRICE, "Label", "CARD"), "==", lit("-6"))],
        applies=("bs",),
    ),
    rule(
        "count-where",
        [cond("c", agg("count_rows_where", "", "Label", "card"), "==", lit("3"))],
        applies=("bs",),
    ),
    rule(
        "sum-vs-field",
        [cond("c", agg("sum_rows", UNIT_PRICE), "<=", field("closing"))],
        applies=("bs",),
    ),
    rule("table-exists", [cond("c", agg("count_rows_where"), "EXISTS")], applies=("bs",)),
    rule(
        "two",
        [cond("a", field("total"), "==", lit("120")), cond("b", field("tax"), "<", lit("10"))],
        severity="flag",
    ),
    rule("all-docs", [cond("c", field("approved_total"), ">", lit("0"))], applies=()),
    rule("empty-rule", []),
]

ROWS = [
    {"Label": "Card payment", UNIT_PRICE: -10.5},
    {"Label": "Card refund", "unit_price": 4.5},
    {"Label": "Transfer", UNIT_PRICE: 100},
    {"Label": "Card fee", UNIT_PRICE: "n/a"},
]
GOOD = {
    "Invoice": {
        "subtotal": 100,
        "tax": 20.0,
        "total": 120.0,
        "quantity": 4,
        "unit_price": 25,
        "parts": 3,
        "currency": "EUR",
        "vendor": "ACME SARL",
        "legal_name": "Acme Sarl Holding",
        "po_number": "PO-1",
        "notes": None,
        "paid": True,
        "issue_date": "2024-01-15",
        "due_date": "2024-02-15",
        "issued_at": "2024-01-02T10:00:00+05:00",
        "tags": ["a"],
        CITY: "paris",
        "address.zip": "75001",
    },
    PURCHASE_ORDER: {"approved_total": 120, "vendor_name": "Acme  sarl"},
    BANK_STATEMENT: {"lines": ROWS, "closing": 120},
}
BAD = {
    "Invoice": {
        **GOOD["Invoice"],
        "tax": 21,
        "total": 120.01,
        "quantity": 3,
        "parts": 7,
        "currency": "USD",
        "vendor": "Other Ltd",
        "po_number": "",
        "notes": "late",
        "paid": False,
        "due_date": "2024-01-01",
        "issue_date": "2023-12-31",
        "issued_at": "2024-01-02T07:00:00+00:00",
        "tags": [],
        CITY: "Lyon",
    },
    PURCHASE_ORDER: {"approved_total": 100, "vendor_name": "Acme"},
    BANK_STATEMENT: {"lines": ROWS[:2], "closing": -100},
}
MISSING = {
    "Invoice": dict.fromkeys(GOOD["Invoice"]),
    BANK_STATEMENT: {"lines": None, "closing": None},
}
MISTYPED = {
    "Invoice": {**GOOD["Invoice"], "total": "120,00", "paid": "yes", "issue_date": "15/01/2024"},
    PURCHASE_ORDER: GOOD[PURCHASE_ORDER],
    BANK_STATEMENT: {"lines": "none", "closing": "1 000"},
}
NO_PO = {"Invoice": GOOD["Invoice"], BANK_STATEMENT: GOOD[BANK_STATEMENT]}

TYPES = {}
for doc in DEFINITION["documents"]:
    for key, fd in leaves(
        WorkflowDefinition.model_validate({"documents": [doc]}).documents[0].schema_fields
    ):
        TYPES[(doc["documentType"], key)] = fd.template_type


def rows_of(case):
    return [
        (key, value, doc_type, TYPES[(doc_type, key)])
        for doc_type, values in case.items()
        for key, value in values.items()
    ]


def main():
    definition = WorkflowDefinition.model_validate({**DEFINITION, "rules": RULES})
    types = schema_types(definition)
    issues = {r.id: rule_issues(r, types) for r in definition.rules}
    doc_types = {d.id: d.document_type for d in definition.documents}
    cases = []
    for name, case in [
        ("good", GOOD),
        ("bad", BAD),
        ("missing", MISSING),
        ("mistyped", MISTYPED),
        ("no_po", NO_PO),
    ]:
        outcomes = evaluate_rules(definition.rules, rows_of(case), doc_types_by_id=doc_types)
        cases.append(
            {
                "name": name,
                "documents": [{"documentType": t, "data": v} for t, v in case.items()],
                "results": {
                    o.rule.id: {
                        "status": o.status,
                        "fields": o.affected_fields,
                        "expression": o.expression,
                    }
                    for o in outcomes
                },
            }
        )
    golden = {
        "definition": {**DEFINITION, "rules": RULES},
        "issues": issues,
        "dumped": definition.model_dump(include={"rules"})["rules"],
        "cases": cases,
    }
    with OUT.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(golden, fh, indent=2, ensure_ascii=False)
        fh.write("\n")


main()
