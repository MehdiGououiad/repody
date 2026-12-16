# repody-rules

Repody's rules engine: typed, deterministic checks on the fields extracted from a run's
documents. It is pure: no I/O, no database, no web framework, no queue (import-linter enforces it).
Core uses this package in per-document pipeline stages. See the [extraction guide](../../docs/EXTRACTION.md)
and [ADR 005](../../docs/adr/005-workflows-and-typed-rules.md).

```python
from repody_rules import Definition, Document, evaluate, validate_definition

definition = Definition.model_validate(workflow_json)  # documents, rules, locale?, timezone?
issues = validate_definition(definition)  # [] when it can be saved
document = Document(id=artifact_id, document_type="Invoice", data=extracted)
results = evaluate(definition, [document], received_at=case.created_at)
```

Store a definition with `model_dump(mode="json")`, because tolerances are `Decimal`. A rule saved
by 1.0 dumps unchanged; fields added later are left out while they are unset.

`evaluate` takes one `Document` per uploaded file: its document type and the model's JSON
object. Two files of one type are never merged. A rule with `each` (or an intra-document
rule) is checked once per file. A cross-document rule that reads a type with two files returns
`error` (`rules.ambiguous_document`).

## Results

There is one `RuleResult` per rule:

- `status`: `passed`, `failed`, `skipped` (a value or a document is missing) or `error` (a
  value does not parse, or the two sides cannot be compared).
- `action`: `flag` or `reject`, from the rule's `severity`.
- `evaluated`: the left and right values and the tolerance.
- `fields`: the field names it read.
- `rows`: the failing row indexes, for `for_each_row`.
- `message_key` and `params`: the web localises these.
- `expression`: the rule read aloud (`describe`).

Store `RULES_ENGINE_VERSION` with the results.

## Rules

A rule holds `conditions`, and all of them must hold. Rules saved by 1.0 keep their JSON and
their results (`tests/golden_1_0.json` was recorded with 1.0's engine).

| Kind       | Nodes                                                                                                                                                                                                      |
| ---------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Predicates | condition (`left operator right`, no `kind`, optional `tolerance {abs, rel}`), `all`, `any`, `for_each_row`, `text_equals`, `within`                                                                       |
| Values     | `field`, `literal`, `calc` (n-ary `+ - * /`), `abs`, `round` (`places`, `mode`), `agg` (`sum`, `min`, `max`, `count`, `where`), `column` (`current` or `previous` row), `date_diff`, `date_shift`, `today` |
| 1.0 values | `arithmetic` (two fields), `aggregate` (`sum_rows`, `sum_rows_where`, `count_rows_where`)                                                                                                                  |

Numbers are `Decimal`. Without a tolerance, two numbers are equal to the 9th decimal place,
as in 1.0. Text in a number or date field counts as missing unless the definition has a
`locale`. With one, `1.250,00` is read in `de-DE`, and text that does not parse is an `error`.
A date-time without an offset is in the definition's `timezone` (UTC by default).

`today` is the day the documents were received (`received_at`), in the same `timezone`. The engine
never reads the clock, so checking a case again later returns the same result.

`text_equals` normalisers are `text`, `name`, `amount` (Babel), `date`, `iban` (a Moroccan RIB is the IBAN it makes), `bic`, `vat`,
and `id` (any python-stdnum `scheme`, such as `fr.siren`). Phone numbers are not supported.

A running balance, where each row is the previous balance plus credit minus debit, within 0.01:

```json
{
  "id": "r-balance",
  "name": "Running balance",
  "appliesTo": ["doc-statement"],
  "conditions": [
    {
      "kind": "for_each_row",
      "table": "lines",
      "predicate": {
        "left": {
          "kind": "calc",
          "op": "-",
          "args": [
            {
              "kind": "calc",
              "op": "+",
              "args": [
                { "kind": "column", "column": "balance", "row": "previous" },
                { "kind": "column", "column": "credit" }
              ]
            },
            { "kind": "column", "column": "debit" }
          ]
        },
        "operator": "==",
        "right": { "kind": "column", "column": "balance" },
        "tolerance": { "abs": "0.01" }
      }
    }
  ]
}
```

## Checks

```sh
uv run ruff check packages/repody-rules
uv run pyright -p packages/repody-rules
uv run --directory packages/repody-rules lint-imports
uv run --directory packages/repody-rules pytest
```
