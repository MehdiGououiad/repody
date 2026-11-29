"""Tier-2 post-extraction semantic façade delegating to ``detectors.semantic.*``."""

from __future__ import annotations

from typing import Any

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.semantic.bank_statement import analyze_bank_statement
from repody_fraud.detectors.semantic.cross_document import analyze_cross_document
from repody_fraud.detectors.semantic.financial import analyze_financial
from repody_fraud.detectors.semantic.identity import (
    analyze_identity,
    compute_mrz_check_digit,
)
from repody_fraud.schemas.policy import (
    DocumentType,
    FraudPolicy,
    get_default_policy,
    resolve_document_type,
)


def _infer_subdoc_type(doc_name: str, fallback: DocumentType) -> DocumentType:
    if fallback != "generic":
        return fallback
    norm = doc_name.strip().lower().replace("-", "_").replace(" ", "_")
    if any(tok in norm for tok in ("bank", "statement", "releve")):
        return "bank_statement"
    if any(tok in norm for tok in ("payslip", "pay_stub", "bulletin", "salary")):
        return "payslip"
    if any(tok in norm for tok in ("passport", "id_card", "idcard", "identity", "visa")):
        return "identity_doc"
    if any(tok in norm for tok in ("invoice", "facture", "credit_note", "bill")):
        return "invoice"
    return "generic"


def _is_multi_document_mapping(extracted_data: dict[str, Any]) -> bool:
    non_none = [v for v in extracted_data.values() if v is not None]
    return bool(non_none) and all(isinstance(v, dict) for v in non_none)


def _analyze_single_document(
    doc_name: str,
    fields: dict[str, Any],
    *,
    document_type: DocumentType,
    policy: FraudPolicy | None,
) -> list[FraudFinding]:
    effective_type = _infer_subdoc_type(doc_name, document_type)
    doc_policy = policy if policy is not None else get_default_policy(effective_type)

    findings: list[FraudFinding] = []
    findings.extend(analyze_identity(doc_name, fields, policy=doc_policy))
    findings.extend(
        analyze_financial(
            doc_name,
            fields,
            document_type=effective_type,
            policy=doc_policy,
        )
    )
    findings.extend(analyze_bank_statement(doc_name, fields, policy=doc_policy))
    return findings


def analyze_cross_field(
    extracted_data: dict[str, Any],
    *,
    document_type: str = "generic",
    policy: FraudPolicy | None = None,
    case_documents: list[dict[str, Any]] | None = None,
) -> list[FraudFinding]:
    """Run Tier-2 semantic bank, financial, identity, and cross-document forensic checks."""
    findings: list[FraudFinding] = []
    resolved_type = resolve_document_type(document_type)

    if extracted_data:
        if _is_multi_document_mapping(extracted_data):
            nested_docs = {k: v for k, v in extracted_data.items() if isinstance(v, dict)}
            for doc_name, fields in nested_docs.items():
                findings.extend(
                    _analyze_single_document(
                        doc_name,
                        fields,
                        document_type=resolved_type,
                        policy=policy,
                    )
                )
            if case_documents is None and len(nested_docs) >= 2:
                findings.extend(
                    analyze_cross_document(
                        [
                            {"doc_name": name, "fields": fields}
                            for name, fields in nested_docs.items()
                        ]
                    )
                )
        else:
            doc_label = resolved_type if resolved_type != "generic" else "document"
            findings.extend(
                _analyze_single_document(
                    doc_label,
                    extracted_data,
                    document_type=resolved_type,
                    policy=policy,
                )
            )

    if case_documents:
        findings.extend(analyze_cross_document(case_documents))

    return findings


def analyze_cross_field_logic(
    extracted_data: dict[str, Any],
    *,
    document_type: str = "generic",
    policy: FraudPolicy | None = None,
    case_documents: list[dict[str, Any]] | None = None,
) -> list[FraudFinding]:
    """Backwards-compatible entry point delegating to ``analyze_cross_field``."""
    return analyze_cross_field(
        extracted_data,
        document_type=document_type,
        policy=policy,
        case_documents=case_documents,
    )


__all__ = [
    "analyze_cross_field",
    "analyze_cross_field_logic",
    "compute_mrz_check_digit",
]
