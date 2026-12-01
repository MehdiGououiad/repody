"""Document-type fraud policy profiles and calibrated risk score breakdown schemas."""

import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, Field

from repody_common.contracts import IdpDocumentContext

DocumentType = Literal["invoice", "bank_statement", "payslip", "identity_doc", "generic"]
DecisionBand = Literal["auto_pass", "four_eyes_review", "short_circuit_reject"]

DEFAULT_POLICY_VERSION = "2026.11-1f2"
_LOCALE_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")


class ScoreBreakdown(BaseModel):
    """Auditable risk-scoring breakdown persisted for EBA / SR 11-7 / EU AI Act traceability."""

    policy_version: str = DEFAULT_POLICY_VERSION
    document_type: DocumentType = "generic"
    decision_band: DecisionBand = "auto_pass"
    hard_signal_codes: list[str] = Field(default_factory=list)
    hard_floor_applied: bool = False
    corroborating_family_scores: dict[str, float] = Field(default_factory=dict)
    noisy_or_score: float = Field(default=0.0, ge=0.0, le=100.0)
    colocation_boost: float = Field(default=0.0, ge=0.0, le=100.0)
    contextual_modifier: float = Field(default=0.0, ge=-50.0, le=50.0)
    single_family_cap_applied: bool = False
    soft_short_circuit_cap_applied: bool = False
    final_score: int = Field(default=0, ge=0, le=100)
    document_context: dict[str, IdpDocumentContext] = Field(default_factory=dict)


class FraudPolicy(BaseModel):
    """Calibrated document-type risk policy controlling thresholds, caps, and domain packs."""

    policy_version: str = DEFAULT_POLICY_VERSION
    document_type: DocumentType = "generic"
    short_circuit_threshold: int = Field(default=80, ge=1, le=100)
    four_eyes_threshold: int = Field(default=40, ge=1, le=100)
    require_hard_signal_for_short_circuit: bool = True
    hard_signal_floor: int = Field(default=85, ge=50, le=100)
    single_family_cap: int = Field(default=55, ge=10, le=100)
    soft_only_cap: int = Field(default=79, ge=10, le=100)
    colocation_boost: int = Field(default=15, ge=0, le=40)
    contextual_standalone_cap: int = Field(default=10, ge=0, le=30)
    contextual_amplification_factor: float = Field(default=1.15, ge=1.0, le=2.0)
    family_weights: dict[str, float] = Field(default_factory=dict)
    allowed_producers: list[str] = Field(default_factory=list)
    enable_benford_check: bool = False
    benford_min_rows: int = Field(default=300, ge=50)
    enable_mobile_kyc_spoof: bool = False
    enable_mrz_check: bool = False


DEFAULT_POLICIES: dict[DocumentType, FraudPolicy] = {
    "invoice": FraudPolicy(
        policy_version=DEFAULT_POLICY_VERSION,
        document_type="invoice",
        short_circuit_threshold=85,
        four_eyes_threshold=45,
        require_hard_signal_for_short_circuit=True,
        allowed_producers=[
            "canva",
            "microsoft word",
            "libreoffice",
            "google docs",
            "wkhtmltopdf",
            "skia/pdf",
        ],
    ),
    "bank_statement": FraudPolicy(
        policy_version=DEFAULT_POLICY_VERSION,
        document_type="bank_statement",
        short_circuit_threshold=80,
        four_eyes_threshold=35,
        require_hard_signal_for_short_circuit=True,
        allowed_producers=[],
        enable_benford_check=True,
        benford_min_rows=300,
    ),
    "payslip": FraudPolicy(
        policy_version=DEFAULT_POLICY_VERSION,
        document_type="payslip",
        short_circuit_threshold=80,
        four_eyes_threshold=38,
        require_hard_signal_for_short_circuit=True,
        allowed_producers=[],
    ),
    "identity_doc": FraudPolicy(
        policy_version=DEFAULT_POLICY_VERSION,
        document_type="identity_doc",
        short_circuit_threshold=80,
        four_eyes_threshold=35,
        require_hard_signal_for_short_circuit=True,
        allowed_producers=[],
        enable_mobile_kyc_spoof=True,
        enable_mrz_check=True,
    ),
    "generic": FraudPolicy(
        policy_version=DEFAULT_POLICY_VERSION,
        document_type="generic",
        short_circuit_threshold=80,
        four_eyes_threshold=40,
        require_hard_signal_for_short_circuit=True,
        allowed_producers=[],
    ),
}


def normalize_locale(raw: str | None) -> str | None:
    """Validate and normalize a BCP-47 locale tag, returning ``None`` when blank or invalid."""
    if not raw:
        return None
    normalized = raw.strip().replace("_", "-")
    if not normalized or len(normalized) > 35 or not _LOCALE_RE.match(normalized):
        return None
    return normalized


def locale_to_country_code(locale: str | None) -> str | None:
    """Extract an ISO 3166-1 alpha-2 region subtag (e.g. ``fr-FR`` -> ``FR``) when present."""
    normalized = normalize_locale(locale)
    if not normalized:
        return None
    for part in normalized.split("-")[1:]:
        if len(part) == 2 and part.isalpha():
            return part.upper()
    return None


def resolve_document_type(raw: str | None) -> DocumentType:
    """Normalize an untrusted document-type string into a known ``DocumentType``."""
    if not raw:
        return "generic"
    ascii_folded = "".join(
        ch for ch in unicodedata.normalize("NFKD", raw) if not unicodedata.combining(ch)
    )
    normalized = re.sub(r"[\s\-']+", "_", ascii_folded.strip().lower()).strip("_")
    aliases: dict[str, DocumentType] = {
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
    if normalized in aliases:
        return aliases[normalized]
    if normalized in DEFAULT_POLICIES:
        return normalized  # type: ignore[return-value]
    return "generic"


def get_default_policy(document_type: str | None = None) -> FraudPolicy:
    """Return a copy of the default ``FraudPolicy`` for ``document_type``."""
    resolved = resolve_document_type(document_type)
    return DEFAULT_POLICIES[resolved].model_copy(deep=True)
