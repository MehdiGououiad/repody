"""Tier-2 post-extraction semantic façade delegating to ``detectors.semantic.*``."""

from __future__ import annotations

import re
from typing import Any

from repody_common.contracts import FraudFinding, IdpDocumentContext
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

_INDEX_SUFFIX_RE = re.compile(r"\[[^\]]*\]$")

_CODE_PARTICIPATING_FIELDS: dict[str, frozenset[str]] = {
    "BANK_RUNNING_BALANCE_IMPOSSIBLE": frozenset(
        {
            "opening_balance",
            "previous_balance",
            "starting_balance",
            "solde_initial",
            "closing_balance",
            "ending_balance",
            "final_balance",
            "solde_final",
            "total_credits",
            "credits_total",
            "total_debits",
            "debits_total",
            "transactions",
            "entries",
            "rows",
            "movements",
            "operations",
        }
    ),
    "ID_DATE_CHRONOLOGY_ERROR": frozenset(
        {
            "birth_date",
            "date_of_birth",
            "dob",
            "expiry_date",
            "expiration_date",
            "issue_date",
            "invoice_date",
            "date",
        }
    ),
    "MRZ_CHECK_DIGIT_FAILED": frozenset({"mrz", "mrz_lines", "machine_readable_zone"}),
    "MRZ_PRINTED_FIELD_MISMATCH": frozenset(
        {
            "mrz",
            "mrz_lines",
            "machine_readable_zone",
            "birth_date",
            "date_of_birth",
            "dob",
            "expiry_date",
            "expiration_date",
            "document_number",
            "passport_number",
            "id_number",
            "nationality",
            "nationality_code",
            "surname",
            "last_name",
            "family_name",
            "given_names",
            "first_name",
            "given_name",
        }
    ),
}


def _infer_subdoc_type(
    doc_name: str,
    fallback: DocumentType,
    context: IdpDocumentContext | None = None,
) -> DocumentType:
    if fallback != "generic":
        return fallback
    if context is not None and context.document_type:
        from_context = resolve_document_type(context.document_type)
        if from_context != "generic":
            return from_context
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


def _resolve_subdoc_policy(
    effective_type: DocumentType,
    policy: FraudPolicy | None,
) -> FraudPolicy:
    if policy is None:
        return get_default_policy(effective_type)
    if policy.document_type == "generic" and effective_type != "generic":
        sub_default = get_default_policy(effective_type)
        return policy.model_copy(
            update={
                "enable_benford_check": (
                    policy.enable_benford_check or sub_default.enable_benford_check
                ),
                "benford_min_rows": (
                    sub_default.benford_min_rows
                    if sub_default.enable_benford_check and not policy.enable_benford_check
                    else policy.benford_min_rows
                ),
                "enable_mrz_check": policy.enable_mrz_check or sub_default.enable_mrz_check,
            }
        )
    return policy


def _finding_uses_unconfirmed_field(
    finding: FraudFinding,
    unconfirmed: frozenset[str],
) -> bool:
    if finding.field_path:
        leaf = _INDEX_SUFFIX_RE.sub("", finding.field_path.rsplit(".", 1)[-1]).strip().lower()
        if leaf in unconfirmed:
            return True
    participating = _CODE_PARTICIPATING_FIELDS.get(finding.code)
    return bool(participating and (participating & unconfirmed))


def _downgrade_unconfirmed_finding(
    item: FraudFinding,
    context: IdpDocumentContext,
    reason: str,
) -> FraudFinding:
    evidence = dict(item.evidence_data or {})
    evidence["extraction_unconfirmed"] = True
    if context.second_read is not None:
        evidence["second_read"] = context.second_read
    return item.model_copy(
        update={
            "signal_class": "corroborating",
            "detail": f"{item.detail} (downgraded from hard signal: {reason})",
            "evidence_data": evidence,
        }
    )


def _apply_extraction_reliability(
    findings: list[FraudFinding],
    context: IdpDocumentContext | None,
) -> list[FraudFinding]:
    """Prevent unconfirmed OCR values from triggering automated hard rejections."""
    if context is None:
        return findings
    unconfirmed = frozenset(
        f.strip().lower() for f in context.unconfirmed_fields if f and f.strip()
    )
    second_read_failed = context.second_read == "failed"
    if not unconfirmed and not second_read_failed:
        return findings

    reason = (
        "second-read verification failed"
        if second_read_failed
        else "extraction field unconfirmed on second read"
    )
    adjusted: list[FraudFinding] = []
    for item in findings:
        should_downgrade = item.signal_class == "hard" and (
            second_read_failed or _finding_uses_unconfirmed_field(item, unconfirmed)
        )
        adjusted.append(
            _downgrade_unconfirmed_finding(item, context, reason) if should_downgrade else item
        )
    return adjusted


def _is_multi_document_mapping(extracted_data: dict[str, Any]) -> bool:
    non_none = [v for v in extracted_data.values() if v is not None]
    return bool(non_none) and all(isinstance(v, dict) for v in non_none)


def _analyze_single_document(
    doc_name: str,
    fields: dict[str, Any],
    *,
    document_type: DocumentType,
    policy: FraudPolicy | None,
    context: IdpDocumentContext | None = None,
) -> list[FraudFinding]:
    effective_type = _infer_subdoc_type(doc_name, document_type, context=context)
    doc_policy = _resolve_subdoc_policy(effective_type, policy)
    locale = context.locale if context is not None else None

    findings: list[FraudFinding] = []
    findings.extend(analyze_identity(doc_name, fields, policy=doc_policy, locale=locale))
    findings.extend(
        analyze_financial(
            doc_name,
            fields,
            document_type=effective_type,
            policy=doc_policy,
            locale=locale,
        )
    )
    findings.extend(analyze_bank_statement(doc_name, fields, policy=doc_policy, locale=locale))
    return _apply_extraction_reliability(findings, context)


def _single_document_context(
    doc_label: str,
    document_context: dict[str, IdpDocumentContext] | None,
) -> IdpDocumentContext | None:
    if not document_context:
        return None
    if doc_label in document_context:
        return document_context[doc_label]
    if len(document_context) == 1:
        return next(iter(document_context.values()))
    return None


def _analyze_multi_documents(
    extracted_data: dict[str, Any],
    *,
    resolved_type: DocumentType,
    policy: FraudPolicy | None,
    contexts: dict[str, IdpDocumentContext],
    run_cross_document: bool,
) -> list[FraudFinding]:
    nested_docs = {k: v for k, v in extracted_data.items() if isinstance(v, dict)}
    findings: list[FraudFinding] = []
    cross_entries: list[dict[str, Any]] = []
    for doc_name, fields in nested_docs.items():
        ctx = contexts.get(doc_name)
        effective_type = _infer_subdoc_type(doc_name, resolved_type, context=ctx)
        findings.extend(
            _analyze_single_document(
                doc_name,
                fields,
                document_type=resolved_type,
                policy=policy,
                context=ctx,
            )
        )
        cross_entries.append(
            {
                "doc_name": doc_name,
                "document_type": effective_type,
                "locale": ctx.locale if ctx is not None else None,
                "fields": fields,
            }
        )
    if run_cross_document and len(cross_entries) >= 2:
        findings.extend(analyze_cross_document(cross_entries))
    return findings


def analyze_cross_field(
    extracted_data: dict[str, Any],
    *,
    document_type: str = "generic",
    policy: FraudPolicy | None = None,
    case_documents: list[dict[str, Any]] | None = None,
    document_context: dict[str, IdpDocumentContext] | None = None,
) -> list[FraudFinding]:
    """Run Tier-2 semantic bank, financial, identity, and cross-document forensic checks."""
    findings: list[FraudFinding] = []
    resolved_type = resolve_document_type(document_type)
    contexts = document_context or {}

    if extracted_data:
        if _is_multi_document_mapping(extracted_data):
            findings.extend(
                _analyze_multi_documents(
                    extracted_data,
                    resolved_type=resolved_type,
                    policy=policy,
                    contexts=contexts,
                    run_cross_document=case_documents is None,
                )
            )
        else:
            doc_label = resolved_type if resolved_type != "generic" else "document"
            ctx = _single_document_context(doc_label, contexts)
            findings.extend(
                _analyze_single_document(
                    doc_label,
                    extracted_data,
                    document_type=resolved_type,
                    policy=policy,
                    context=ctx,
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
    document_context: dict[str, IdpDocumentContext] | None = None,
) -> list[FraudFinding]:
    """Backwards-compatible entry point delegating to ``analyze_cross_field``."""
    return analyze_cross_field(
        extracted_data,
        document_type=document_type,
        policy=policy,
        case_documents=case_documents,
        document_context=document_context,
    )


__all__ = [
    "analyze_cross_field",
    "analyze_cross_field_logic",
    "compute_mrz_check_digit",
]
