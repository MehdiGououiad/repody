"""Why a case waits for a person, for its row in the list."""

from collections.abc import Iterable
from typing import Any, Literal

from pydantic import BaseModel, Field

from repody_common.contracts import IdpDocumentExtraction

REVIEW_REASONS = "review_reasons"  # its key in a stage's output

ReviewReasonKind = Literal[
    "authenticity",
    "unreadable",
    "other_document",
    "several_invoices",
    "pages_not_read",
    "rules_failed",
    "rules_not_checked",
    "required_empty",
    "values",
    "approval",
]


class ReviewReason(BaseModel):
    kind: ReviewReasonKind
    count: int = Field(default=1, ge=1, description="How many documents, rules or values.")


def reading_reasons(
    reports: Iterable[IdpDocumentExtraction], rule_counts: dict[str, int]
) -> list[ReviewReason]:
    """What a person has to look at after a reading, the most serious first."""
    reports = list(reports)
    empty = sum(check.reason == "required" for r in reports for check in r.checks.values())
    counts: dict[ReviewReasonKind, int] = {
        "unreadable": sum(
            r.meta.error is not None or (bool(r.fields) and not r.meta.fields_extracted)
            for r in reports
        ),
        "other_document": sum(r.meta.other_kind is not None for r in reports),
        "several_invoices": sum(r.meta.invoice_count is not None for r in reports),
        "pages_not_read": sum(r.meta.pages_sent < r.meta.pages_rendered for r in reports),
        "rules_failed": rule_counts.get("failed", 0),
        "rules_not_checked": rule_counts.get("skipped", 0) + rule_counts.get("error", 0),
        "required_empty": empty,
        "values": sum(len(r.unconfirmed) for r in reports) - empty,
    }
    return [ReviewReason(kind=kind, count=count) for kind, count in counts.items() if count]


def waiting_reasons(stages: Iterable[tuple[bool, dict[str, Any]]]) -> list[ReviewReason]:
    """``stages``: for each step since the last decision, whether it asked for a person, and its
    output. Empty when a step asked without saying why (it ran before reasons were recorded)."""
    reasons: list[ReviewReason] = []
    for asked, output in stages:
        if not asked:
            continue
        if REVIEW_REASONS in output:
            reasons += [ReviewReason.model_validate(item) for item in output[REVIEW_REASONS]]
        elif "documents" in output:
            return []
        else:
            reasons.append(ReviewReason(kind="authenticity"))
    return reasons or [ReviewReason(kind="approval")]
