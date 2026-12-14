"""Document types and the version of the review rule."""

import re
import unicodedata
from typing import Literal, get_args

DocumentType = Literal["invoice", "bank_statement", "payslip", "identity_doc", "generic"]

# Bumped whenever the checks or the review rule change, so a decision can be traced to them.
POLICY_VERSION = "2026.12-trust-v2"

_ALIASES: dict[str, DocumentType] = {
    "facture": "invoice",
    "releve_bancaire": "bank_statement",
    "releve_identite_bancaire": "bank_statement",
    "rib": "bank_statement",
    "bulletin_de_paie": "payslip",
    "fiche_de_paie": "payslip",
    "identity_document": "identity_doc",
    "id_card": "identity_doc",
    "idcard": "identity_doc",
    "cnie": "identity_doc",
    "cine": "identity_doc",
    "cin": "identity_doc",
    "carte_identite": "identity_doc",
    "carte_d_identite": "identity_doc",
    "carte_nationale_d_identite": "identity_doc",
    "passport": "identity_doc",
    "passeport": "identity_doc",
}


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
