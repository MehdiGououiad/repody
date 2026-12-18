"""Turn findings into a review decision. Nothing is rejected automatically.

Every finding belongs to one of seven mutually exclusive dimensions:
- ``INTEGRITY_CODES``: cryptographic proofs failed (invalid signature, post-sign modification,
  shadow attack, invalid timestamp, untrusted signer when a trust store is configured).
- ``CONTRADICTION_CODES``: deterministic self-contradictions inside the file (text or rendered
  visual changes between saved PDF revisions, opaque vector/image/annotation cover-ups over text,
  localized EXIF thumbnail tampering).
- ``AI_CODES``: signed provenance in the file declares generative AI.
- ``EDITED_IMAGE_CODES``: an image says a program that paints over pixels saved it. Alone in its
  family in going to review: on an image no other check can say whether the amount was redrawn.
- ``NOT_INSPECTED`` (coverage): the file could not be fully checked (unsupported type, encrypted,
  size/page/sandbox limit, unreadable structure, unverified signature or revision).
- ``METADATA_ONLY``: an image, whose pixels no check reads. It is said to the reviewer and sets
  ``incomplete_page_coverage``, like an image inside a PDF it does not route to review.
- Everything else (PDF editor and photo app names, font subsets, benign incremental saves, embedded files/JS,
  timestamp skew) is ``context`` shown to the reviewer and never routes to review on its own.
"""

from __future__ import annotations

from repody_common.contracts import FraudFinding, FraudSeverity
from repody_fraud.detectors.intake import (
    FILE_ENCRYPTED,
    FILE_LIMIT_EXCEEDED,
    FILE_TYPE_NOT_ALLOWED,
    FILE_UNREADABLE,
)

INCOMPLETE_COVERAGE = "INCOMPLETE_PAGE_COVERAGE"
METADATA_ONLY = "IMAGE_METADATA_ONLY"

# Cryptographic integrity failures.
INTEGRITY_CODES = frozenset(
    {
        "PDF_SIG_INVALID",
        "PDF_SIG_MODIFIED_AFTER_SIGNING",
        "PDF_SIG_SHADOW_ATTACK",
        "PDF_SIG_TIMESTAMP_INVALID",
        "PDF_SIG_SIGNER_NOT_TRUSTED",
        "C2PA_INTEGRITY_INVALID",
    }
)

# Deterministic structural/visual self-contradictions inside the file.
CONTRADICTION_CODES = frozenset(
    {
        "PDF_REVISION_TEXT_ALTERED",
        "PDF_REVISION_AMOUNT_ALTERED",
        "PDF_REVISION_VISUAL_ALTERED",
        "PDF_TEXT_COVERED",
        "PDF_HIDDEN_TEXT",
        "PDF_IMAGE_OVER_TEXT",
        "PDF_ANNOTATION_OVER_TEXT",
        "PDF_XML_MISMATCH",
        "BARCODE_SPOOFED_OFFICIAL_DOMAIN",
        "BARCODE_DATA_MISMATCH",
        "MRZ_CHECKSUM_INVALID",
        "IMAGE_EXIF_THUMBNAIL_MISMATCH",
    }
)

# The file itself says it was made or edited with generative AI.
AI_CODES = frozenset({"C2PA_AI_GENERATED_DISCLOSED"})

# A program that paints over pixels saved the image.
EDITED_IMAGE_CODES = frozenset({"IMAGE_PIXEL_EDITOR"})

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

REVIEW_CODES = INTEGRITY_CODES | CONTRADICTION_CODES | AI_CODES | EDITED_IMAGE_CODES | NOT_INSPECTED

_RANK: dict[FraudSeverity, int] = {"clean": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
_SCORE: dict[FraudSeverity, int] = {"clean": 0, "low": 10, "medium": 30, "high": 60, "critical": 80}


def score_findings(findings: list[FraudFinding]) -> tuple[int, FraudSeverity, list[str]]:
    """The risk score and severity of the worst finding, and the codes that need a person."""
    severity: FraudSeverity = "clean"
    for finding in findings:
        if _RANK[finding.severity] > _RANK[severity]:
            severity = finding.severity
    review_codes = sorted({f.code for f in findings if f.code in REVIEW_CODES})
    return _SCORE[severity], severity, review_codes
