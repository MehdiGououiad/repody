"""Repody's rules engine: typed, deterministic checks on extracted document fields.

The package has no I/O. It validates workflow definitions and evaluates the same rules against
extracted or corrected fields.
"""

from repody_rules.catalog import Catalog, TemplateTypeInfo, catalog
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
    "Catalog",
    "Definition",
    "Document",
    "Issue",
    "Predicate",
    "Rule",
    "RuleResult",
    "TemplateTypeInfo",
    "Tolerance",
    "Value",
    "catalog",
    "describe",
    "evaluate",
    "field_key",
    "operators_for",
    "validate_definition",
]
