"""Rules saved by 1.0 parse, dump, validate and evaluate as they did.

``golden_1_0.json`` was recorded by running 1.0's engine (``backend/src/repody/rules``) on the
rules and documents it holds; each document there is one uploaded file.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from helpers import RECEIVED_AT

from repody_rules import Definition, Document, evaluate, validate_definition

GOLDEN: dict[str, Any] = json.loads(
    (Path(__file__).parent / "golden_1_0.json").read_text(encoding="utf-8")
)
DEFINITION = Definition.model_validate(GOLDEN["definition"])


def test_rules_dump_in_their_1_0_shape():
    assert [r.model_dump() for r in DEFINITION.rules] == GOLDEN["dumped"]
    assert [r.model_dump(mode="json") for r in DEFINITION.rules] == GOLDEN["dumped"]


def test_new_kinds_round_trip_through_json():
    """Store rules with ``model_dump(mode="json")``: a tolerance is a Decimal."""
    rule = {
        "id": "r",
        "name": "New",
        "scope": "cross",
        "appliesTo": [],
        "severity": "flag",
        "version": 2,
        "tolerance": {"abs": "0.01", "rel": None},
        "each": "payslip",
        "conditions": [
            {
                "kind": "for_each_row",
                "id": "",
                "table": "lines",
                "predicate": {
                    "id": "c",
                    "left": {"kind": "agg", "fn": "count", "table": "lines", "column": ""},
                    "operator": ">",
                    "right": {"kind": "literal", "value": "0"},
                },
            }
        ],
    }
    parsed = Definition.model_validate({"rules": [rule]}).rules[0]
    assert parsed.model_dump(mode="json") == rule


def test_rules_valid_in_1_0_are_valid():
    issues = {(i.rule_id, i.message) for i in validate_definition(DEFINITION)}
    expected = {
        (rule_id, message.split(": ", 1)[1])
        for rule_id, messages in GOLDEN["issues"].items()
        for message in messages
    }
    assert issues == expected


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=lambda case: case["name"])
def test_results_match_1_0(case: dict[str, Any]):
    documents = [Document.model_validate(d) for d in case["documents"]]
    results = {r.rule_id: r for r in evaluate(DEFINITION, documents, received_at=RECEIVED_AT)}
    for rule_id, expected in case["results"].items():
        result = results[rule_id]
        got = (result.status, result.fields, result.expression)
        assert got == (expected["status"], expected["fields"], expected["expression"]), rule_id
