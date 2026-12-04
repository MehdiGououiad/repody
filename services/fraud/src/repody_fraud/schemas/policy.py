"""Document types and the recorded decision of a scan."""

import re
import unicodedata
from typing import Literal, get_args

from pydantic import BaseModel, Field

DocumentType = Literal["invoice", "bank_statement", "payslip", "identity_doc", "generic"]
DecisionBand = Literal["auto_pass", "four_eyes_review", "short_circuit_reject"]

# Bumped whenever the checks or the review rule change, so a decision can be traced to them.
POLICY_VERSION = "2026.12-signature-review"

_ALIASES: dict[str, DocumentType] = {
    "facture": "invoice",
    "releve_bancaire": "bank_statement",
    "bulletin_de_paie": "payslip",
    "fiche_de_paie": "payslip",
    "identity_document": "identity_doc",
    "id_card": "identity_doc",
    "idcard": "identity_doc",
    "carte_identite": "identity_doc",
    "carte_d_identite": "identity_doc",
    "carte_nationale_d_identite": "identity_doc",
    "passport": "identity_doc",
    "passeport": "identity_doc",
}


class ScoreBreakdown(BaseModel):
    """Why a scan was or wasn't sent to review, kept with the analysis for traceability."""

    policy_version: str = POLICY_VERSION
    document_type: DocumentType = "generic"
    decision_band: DecisionBand = "auto_pass"
    review_codes: list[str] = Field(default_factory=list)
    final_score: int = Field(default=0, ge=0, le=100)


def resolve_document_type(raw: str | None) -> DocumentType:
    """Map an untrusted document-type label to a known ``DocumentType`` (``generic`` otherwise)."""
    if not raw:
        return "generic"
    folded = "".join(
        ch for ch in unicodedata.normalize("NFKD", raw) if not unicodedata.combining(ch)
    )
    normalized = re.sub(r"[\s\-']+", "_", folded.strip().lower()).strip("_")
    if normalized in _ALIASES:
        return _ALIASES[normalized]
    for known in get_args(DocumentType):
        if normalized == known:
            return known
    return "generic"
