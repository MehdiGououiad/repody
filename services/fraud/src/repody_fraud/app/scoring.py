"""Turn findings into a review decision. Nothing is rejected automatically.

Fraud decides whether a person should look: the codes in ``REVIEW_CODES`` (a broken signature, a
change after signing, text that changed between saved versions, opaque whiteout or an annotation over text, image
timestamp paradoxes) and a document it could not fully inspect (``NOT_INSPECTED``: another file
type, encrypted, over a size limit, unreadable, unverified signature, unreadable revision) send it
to review. Everything else, JavaScript, attached files, and editor metadata included, is context
shown to the reviewer.
"""

from __future__ import annotations

from repody_common.contracts import FraudFinding, FraudSeverity
from repody_fraud.detectors.intake import (
    FILE_ENCRYPTED,
    FILE_LIMIT_EXCEEDED,
    FILE_TYPE_NOT_ALLOWED,
    FILE_UNREADABLE,
)
from repody_fraud.schemas.policy import DocumentType, ScoreBreakdown

INCOMPLETE_COVERAGE = "INCOMPLETE_PAGE_COVERAGE"

# A document with one of these was not (fully) checked: ``incomplete_page_coverage`` is set.
NOT_INSPECTED = frozenset(
    {
        INCOMPLETE_COVERAGE,
        FILE_TYPE_NOT_ALLOWED,
        FILE_ENCRYPTED,
        FILE_LIMIT_EXCEEDED,
        FILE_UNREADABLE,
        "PDF_SIG_TIMESTAMP_UNVERIFIED",
        "PDF_SIG_UNREADABLE",
        "PDF_SIG_UNVERIFIED",
        "PDF_REVISION_UNREADABLE",
    }
)

REVIEW_CODES = NOT_INSPECTED | frozenset(
    {
        "PDF_SIG_INVALID",
        "PDF_SIG_MODIFIED_AFTER_SIGNING",
        "PDF_SIG_SHADOW_ATTACK",
        "PDF_SIG_TIMESTAMP_INVALID",
        "PDF_SIG_SIGNER_NOT_TRUSTED",
        "PDF_REVISION_TEXT_ALTERED",
        "PDF_REVISION_AMOUNT_ALTERED",
        "PDF_TEXT_COVERED",
        "PDF_ANNOTATION_OVER_TEXT",
        "PDF_HIDDEN_TEXT",
        "IMAGE_TIMESTAMP_PARADOX",
    }
)

_RANK: dict[FraudSeverity, int] = {"clean": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
_SCORE: dict[FraudSeverity, int] = {"clean": 0, "low": 10, "medium": 30, "high": 60, "critical": 80}


def score_findings(
    findings: list[FraudFinding], *, document_type: DocumentType
) -> tuple[int, FraudSeverity, bool, ScoreBreakdown]:
    """The risk score and severity of the worst finding, and whether a person must review."""
    severity: FraudSeverity = "clean"
    for finding in findings:
        if _RANK[finding.severity] > _RANK[severity]:
            severity = finding.severity
    review_codes = sorted({f.code for f in findings if f.code in REVIEW_CODES})
    requires_review = bool(review_codes)
    score = _SCORE[severity]
    breakdown = ScoreBreakdown(
        document_type=document_type,
        decision_band="four_eyes_review" if requires_review else "auto_pass",
        review_codes=review_codes,
        final_score=score,
    )
    return score, severity, requires_review, breakdown
