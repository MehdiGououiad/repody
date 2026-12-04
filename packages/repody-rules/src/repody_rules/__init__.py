"""Repody's rules engine: typed, deterministic checks on extracted document fields.

Pure: no I/O, no database, no web framework. The IDP worker evaluates rules in a pipeline;
Core validates a definition on save and re-checks a maker's correction with the same version.
"""

from repody_rules.describe import describe
from repody_rules.evaluate import evaluate
from repody_rules.model import (
    Definition,
    Document,
    Issue,
    Predicate,
    Rule,
    RuleResult,
    Tolerance,
    Value,
)
from repody_rules.schema import field_key, operators_for
from repody_rules.validate import validate_definition

# Stored on every result: a result is reproduced by the same engine version.
RULES_ENGINE_VERSION = "2.0.0"

__all__ = [
    "RULES_ENGINE_VERSION",
    "Definition",
    "Document",
    "Issue",
    "Predicate",
    "Rule",
    "RuleResult",
    "Tolerance",
    "Value",
    "describe",
    "evaluate",
    "field_key",
    "operators_for",
    "validate_definition",
]
