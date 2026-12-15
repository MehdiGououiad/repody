from datetime import UTC, datetime
from typing import Any

from repody_rules import Definition, Document, RuleResult, evaluate

RECEIVED_AT = datetime(2024, 3, 30, 23, 30, tzinfo=UTC)


def schema(**fields: str | dict[str, str]) -> list[dict[str, Any]]:
    """``total="number", lines={"amount": "number"}`` (a dict is an object-array's columns)."""
    return [
        {"name": name, "templateType": kind}
        if isinstance(kind, str)
        else {
            "name": name,
            "templateType": "object-array",
            "children": [{"name": c, "templateType": t} for c, t in kind.items()],
        }
        for name, kind in fields.items()
    ]


def definition(
    rules: list[dict[str, Any]], documents: dict[str, list[dict[str, Any]]], **extra: Any
) -> Definition:
    """Documents by type (their id is the type) and rules, as the builder writes them."""
    docs = [{"id": t, "documentType": t, "schema": s} for t, s in documents.items()]
    return Definition.model_validate({"documents": docs, "rules": rules, **extra})


def run(defn: Definition, *documents: tuple[str, dict[str, Any]]) -> list[RuleResult]:
    return evaluate(
        defn,
        [Document(id=f"d{i}", document_type=t, data=d) for i, (t, d) in enumerate(documents)],
        received_at=RECEIVED_AT,
    )


def rule(*conditions: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"id": "r", "name": "Rule", "conditions": list(conditions), **extra}


def field(name: str) -> dict[str, Any]:
    return {"kind": "field", "field": name}


def lit(value: str) -> dict[str, Any]:
    return {"kind": "literal", "value": value}


def col(name: str, row: str = "current") -> dict[str, Any]:
    return {"kind": "column", "column": name, "row": row}


def calc(op: str, *args: dict[str, Any]) -> dict[str, Any]:
    return {"kind": "calc", "op": op, "args": list(args)}


def cond(
    left: dict[str, Any], op: str = "==", right: dict[str, Any] | None = None, **extra: Any
) -> dict[str, Any]:
    return {"id": "c", "left": left, "operator": op, "right": right, **extra}
