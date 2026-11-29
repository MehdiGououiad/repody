"""Tier-2 case-level cross-document entity, IBAN, employer, and chronology consistency checks."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from rapidfuzz import fuzz

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.semantic.financial import first_field, parse_date, to_decimal

_NAME_SIMILARITY_THRESHOLD = 75.0
_EMPLOYER_SIMILARITY_THRESHOLD = 70.0
_HONORIFICS = frozenset({"MR", "MRS", "MS", "MISS", "M", "MME", "MLLE", "DR", "MONSIEUR", "MADAME"})
_SALARY_TYPES = frozenset({"salary", "payroll", "wages", "salaire", "paie"})
_SALARY_KEYWORDS = (
    "salary",
    "payroll",
    "salaire",
    "paie",
    "remuneration",
    "wages",
    "virement salaire",
)


@dataclass(frozen=True, slots=True)
class _DocSummary:
    label: str
    kind: str
    fields: dict[str, Any]
    raw_name: str | None
    norm_name: str | None
    iban: str | None
    employer: str | None
    birth_date: date | None
    expiry_date: date | None
    doc_date: date | None
    net_pay: Decimal | None
    ytd_gross: Decimal | None


def _normalize_text(raw: str) -> str:
    decomposed = unicodedata.normalize("NFKD", raw)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^A-Z0-9\s]", " ", ascii_only.upper())
    return " ".join(cleaned.split())


def _normalize_person_name(raw: str) -> str:
    tokens = [tok for tok in _normalize_text(raw).split() if tok not in _HONORIFICS]
    return " ".join(tokens)


def _infer_doc_kind(label: str, fields: dict[str, Any]) -> str:
    raw_type = str(
        first_field(fields, ("document_type", "doc_type", "type", "kind")) or label
    ).strip()
    norm = raw_type.lower().replace("-", "_").replace(" ", "_")
    if any(tok in norm for tok in ("bank", "statement", "releve")):
        return "bank_statement"
    if any(tok in norm for tok in ("payslip", "pay_stub", "bulletin", "salary_slip")):
        return "payslip"
    if any(tok in norm for tok in ("id_card", "idcard", "passport", "identity", "visa", "cni")):
        return "identity_doc"
    if any(tok in norm for tok in ("invoice", "facture", "bill", "credit_note")):
        return "invoice"

    if first_field(fields, ("transactions", "opening_balance", "closing_balance")) is not None:
        return "bank_statement"
    if first_field(fields, ("gross_pay", "net_pay", "salaire_brut", "salaire_net")) is not None:
        return "payslip"
    if first_field(fields, ("mrz", "mrz_lines", "passport_number", "document_number")) is not None:
        return "identity_doc"
    return "generic"


def _extract_person_name(fields: dict[str, Any]) -> str | None:
    direct = first_field(
        fields,
        (
            "holder_name",
            "account_holder",
            "employee_name",
            "full_name",
            "customer_name",
            "client_name",
            "name",
        ),
    )
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    given = str(first_field(fields, ("given_names", "first_name", "given_name")) or "").strip()
    surname = str(first_field(fields, ("surname", "last_name", "family_name")) or "").strip()
    combined = f"{given} {surname}".strip()
    return combined or None


def _extract_iban(fields: dict[str, Any]) -> str | None:
    raw = first_field(
        fields,
        ("iban", "account_iban", "bank_iban", "employee_iban", "payment_iban", "salary_iban"),
    )
    if not isinstance(raw, str) or not raw.strip():
        return None
    return re.sub(r"\s+", "", raw.strip().upper())


def _unpack_document(idx: int, doc: dict[str, Any]) -> _DocSummary:
    if isinstance(doc.get("fields"), dict):
        fields: dict[str, Any] = doc["fields"]
        label = str(doc.get("doc_name") or doc.get("document_type") or f"doc_{idx}")
        kind = _infer_doc_kind(str(doc.get("document_type") or label), fields)
    else:
        fields = doc
        label = str(
            first_field(doc, ("doc_name", "document_name", "document_type", "type")) or f"doc_{idx}"
        )
        kind = _infer_doc_kind(label, fields)

    raw_name = _extract_person_name(fields)
    norm_name = _normalize_person_name(raw_name) if raw_name else None
    employer_raw = first_field(fields, ("employer_name", "employer", "company_name"))
    employer = (
        employer_raw.strip() if isinstance(employer_raw, str) and employer_raw.strip() else None
    )

    doc_date = parse_date(
        first_field(
            fields,
            (
                "pay_date",
                "payslip_date",
                "statement_end_date",
                "statement_date",
                "invoice_date",
                "issue_date",
                "period_end",
                "date",
            ),
        )
    )
    return _DocSummary(
        label=label,
        kind=kind,
        fields=fields,
        raw_name=raw_name,
        norm_name=norm_name or None,
        iban=_extract_iban(fields),
        employer=employer,
        birth_date=parse_date(first_field(fields, ("birth_date", "date_of_birth", "dob"))),
        expiry_date=parse_date(first_field(fields, ("expiry_date", "expiration_date"))),
        doc_date=doc_date,
        net_pay=to_decimal(
            first_field(fields, ("net_pay", "net_salary", "net_a_payer", "salaire_net"))
        ),
        ytd_gross=to_decimal(first_field(fields, ("ytd_gross", "cumul_brut", "gross_ytd"))),
    )


def _extract_salary_credits(
    statement: _DocSummary, target_net_pay: Decimal | None
) -> list[tuple[str, Decimal]]:
    raw_txs = first_field(
        statement.fields, ("transactions", "entries", "rows", "movements", "operations")
    )
    if not isinstance(raw_txs, list):
        return []

    salary_rows: list[tuple[str, Decimal]] = []
    for tx in raw_txs:
        if not isinstance(tx, dict):
            continue
        credit = to_decimal(first_field(tx, ("credit", "credit_amount", "deposit", "inflow", "cr")))
        if credit is None:
            amt = to_decimal(first_field(tx, ("amount", "value", "montant")))
            if amt is not None and amt > 0:
                credit = amt
        if credit is None or credit <= 0:
            continue

        tx_type = str(first_field(tx, ("type", "category", "payment_type")) or "").strip().lower()
        counterparty = str(
            first_field(tx, ("counterparty", "sender", "payer", "originator")) or ""
        ).strip()
        desc = str(first_field(tx, ("description", "label", "memo", "narrative")) or "").strip()
        combined_text = f"{counterparty} {desc}".strip()
        combined_lower = combined_text.lower()

        is_salary_tagged = tx_type in _SALARY_TYPES or any(
            kw in combined_lower for kw in _SALARY_KEYWORDS
        )
        matches_net_pay = target_net_pay is not None and abs(credit - target_net_pay) <= Decimal(
            "1.00"
        )

        if (is_salary_tagged or matches_net_pay) and combined_text:
            salary_rows.append((combined_text, credit))
    return salary_rows


def analyze_cross_document(documents: list[dict[str, Any]]) -> list[FraudFinding]:
    """Compare entities, IBANs, employers, and chronology across documents in the same banking case."""
    if len(documents) < 2:
        return []

    summaries = [
        _unpack_document(idx, doc) for idx, doc in enumerate(documents) if isinstance(doc, dict)
    ]
    if len(summaries) < 2:
        return []

    findings: list[FraudFinding] = []

    # 1. Holder name fuzzy similarity (rapidfuzz token_sort_ratio < 75)
    for i in range(len(summaries)):
        for j in range(i + 1, len(summaries)):
            doc_a, doc_b = summaries[i], summaries[j]
            if not doc_a.norm_name or not doc_b.norm_name:
                continue
            similarity = float(fuzz.token_sort_ratio(doc_a.norm_name, doc_b.norm_name))
            if similarity < _NAME_SIMILARITY_THRESHOLD:
                findings.append(
                    FraudFinding(
                        detector="cross_document",
                        tier=2,
                        code="CROSS_DOC_NAME_MISMATCH",
                        severity="high",
                        title="Holder name disagrees across case documents",
                        detail=(
                            f"[{doc_a.label} vs {doc_b.label}] '{doc_a.raw_name}' vs "
                            f"'{doc_b.raw_name}' (token_sort_ratio={similarity:.1f} < "
                            f"{_NAME_SIMILARITY_THRESHOLD:.0f})."
                        ),
                        signal_class="corroborating",
                        signal_family="cross_document",
                        confidence=0.85,
                        field_path=f"{doc_a.label}.holder_name",
                        evidence_data={
                            "kind": "cross_doc_name_mismatch",
                            "doc_a": doc_a.label,
                            "name_a": doc_a.raw_name,
                            "doc_b": doc_b.label,
                            "name_b": doc_b.raw_name,
                            "similarity": round(similarity, 2),
                            "threshold": _NAME_SIMILARITY_THRESHOLD,
                        },
                    )
                )

    payslips = [s for s in summaries if s.kind == "payslip"]
    statements = [s for s in summaries if s.kind == "bank_statement"]
    identities = [s for s in summaries if s.kind == "identity_doc"]

    # 2. IBAN mismatch between payslip and bank statement
    for ps in payslips:
        for bs in statements:
            if ps.iban and bs.iban and ps.iban != bs.iban:
                findings.append(
                    FraudFinding(
                        detector="cross_document",
                        tier=2,
                        code="CROSS_DOC_IBAN_MISMATCH",
                        severity="high",
                        title="Payslip payout IBAN disagrees with bank statement IBAN",
                        detail=(
                            f"[{ps.label} vs {bs.label}] Payslip IBAN '{ps.iban}' != "
                            f"bank statement IBAN '{bs.iban}'."
                        ),
                        signal_class="corroborating",
                        signal_family="cross_document",
                        confidence=0.88,
                        field_path=f"{ps.label}.iban",
                        evidence_data={
                            "kind": "cross_doc_iban_mismatch",
                            "payslip_doc": ps.label,
                            "payslip_iban": ps.iban,
                            "statement_doc": bs.label,
                            "statement_iban": bs.iban,
                        },
                    )
                )

    # 3. Employer name mismatch between payslip and bank salary credit description
    for ps in payslips:
        if not ps.employer:
            continue
        norm_emp = _normalize_text(ps.employer)
        if not norm_emp:
            continue
        for bs in statements:
            salary_rows = _extract_salary_credits(bs, ps.net_pay)
            if not salary_rows:
                continue
            best_sim = 0.0
            for desc_text, _amt in salary_rows:
                norm_desc = _normalize_text(desc_text)
                sim = max(
                    float(fuzz.partial_ratio(norm_emp, norm_desc)),
                    float(fuzz.token_set_ratio(norm_emp, norm_desc)),
                )
                best_sim = max(best_sim, sim)
            if best_sim < _EMPLOYER_SIMILARITY_THRESHOLD:
                findings.append(
                    FraudFinding(
                        detector="cross_document",
                        tier=2,
                        code="CROSS_DOC_EMPLOYER_MISMATCH",
                        severity="high",
                        title="Payslip employer name disagrees with bank salary credit description",
                        detail=(
                            f"[{ps.label} vs {bs.label}] Employer '{ps.employer}' did not match "
                            f"salary credit description(s) (best similarity={best_sim:.1f} < "
                            f"{_EMPLOYER_SIMILARITY_THRESHOLD:.0f})."
                        ),
                        signal_class="corroborating",
                        signal_family="cross_document",
                        confidence=0.82,
                        field_path=f"{ps.label}.employer_name",
                        evidence_data={
                            "kind": "cross_doc_employer_mismatch",
                            "payslip_doc": ps.label,
                            "statement_doc": bs.label,
                            "employer_name": ps.employer,
                            "salary_descriptions": [text for text, _ in salary_rows],
                            "best_similarity": round(best_sim, 2),
                            "threshold": _EMPLOYER_SIMILARITY_THRESHOLD,
                        },
                    )
                )

    # 4. Chronology contradictions across documents
    # 4a. Conflicting birth dates across any pair of documents
    for i in range(len(summaries)):
        for j in range(i + 1, len(summaries)):
            doc_a, doc_b = summaries[i], summaries[j]
            if doc_a.birth_date and doc_b.birth_date and doc_a.birth_date != doc_b.birth_date:
                findings.append(
                    FraudFinding(
                        detector="cross_document",
                        tier=2,
                        code="CROSS_DOC_CHRONOLOGY_CONFLICT",
                        severity="high",
                        title="Date of birth disagrees across case documents",
                        detail=(
                            f"[{doc_a.label} vs {doc_b.label}] birth_date "
                            f"{doc_a.birth_date.isoformat()} != {doc_b.birth_date.isoformat()}."
                        ),
                        signal_class="corroborating",
                        signal_family="cross_document",
                        confidence=0.90,
                        field_path=f"{doc_a.label}.birth_date",
                        evidence_data={
                            "kind": "cross_doc_chronology_conflict",
                            "conflict_type": "birth_date_mismatch",
                            "doc_a": doc_a.label,
                            "date_a": doc_a.birth_date.isoformat(),
                            "doc_b": doc_b.label,
                            "date_b": doc_b.birth_date.isoformat(),
                        },
                    )
                )

    # 4b. Identity document expiry/birth vs financial document dates
    non_identity = [s for s in summaries if s.kind != "identity_doc"]
    for id_doc in identities:
        for fin_doc in non_identity:
            if fin_doc.doc_date is None:
                continue
            if id_doc.expiry_date is not None and id_doc.expiry_date < fin_doc.doc_date:
                findings.append(
                    FraudFinding(
                        detector="cross_document",
                        tier=2,
                        code="CROSS_DOC_CHRONOLOGY_CONFLICT",
                        severity="medium",
                        title="Identity document expired prior to financial document date",
                        detail=(
                            f"[{id_doc.label} vs {fin_doc.label}] ID expired on "
                            f"{id_doc.expiry_date.isoformat()}, before {fin_doc.label} date "
                            f"{fin_doc.doc_date.isoformat()}."
                        ),
                        signal_class="corroborating",
                        signal_family="cross_document",
                        confidence=0.80,
                        field_path=f"{id_doc.label}.expiry_date",
                        evidence_data={
                            "kind": "cross_doc_chronology_conflict",
                            "conflict_type": "id_expired_before_doc",
                            "id_doc": id_doc.label,
                            "expiry_date": id_doc.expiry_date.isoformat(),
                            "other_doc": fin_doc.label,
                            "other_date": fin_doc.doc_date.isoformat(),
                        },
                    )
                )
            if id_doc.birth_date is not None:
                age_years = (fin_doc.doc_date - id_doc.birth_date).days / 365.25
                if age_years < 14.0:
                    findings.append(
                        FraudFinding(
                            detector="cross_document",
                            tier=2,
                            code="CROSS_DOC_CHRONOLOGY_CONFLICT",
                            severity="high",
                            title="Document date is chronologically incompatible with holder birth date",
                            detail=(
                                f"[{id_doc.label} vs {fin_doc.label}] Holder born "
                                f"{id_doc.birth_date.isoformat()} cannot hold {fin_doc.label} "
                                f"dated {fin_doc.doc_date.isoformat()}."
                            ),
                            signal_class="corroborating",
                            signal_family="cross_document",
                            confidence=0.88,
                            field_path=f"{fin_doc.label}.date",
                            evidence_data={
                                "kind": "cross_doc_chronology_conflict",
                                "conflict_type": "birth_date_vs_doc_date",
                                "id_doc": id_doc.label,
                                "birth_date": id_doc.birth_date.isoformat(),
                                "other_doc": fin_doc.label,
                                "other_date": fin_doc.doc_date.isoformat(),
                            },
                        )
                    )

    # 4c. Multi-payslip YTD monotonicity within the same calendar year
    dated_payslips = [ps for ps in payslips if ps.doc_date is not None and ps.ytd_gross is not None]
    dated_payslips.sort(key=lambda ps: ps.doc_date or date.min)
    for idx in range(1, len(dated_payslips)):
        earlier, later = dated_payslips[idx - 1], dated_payslips[idx]
        if (
            earlier.doc_date is not None
            and later.doc_date is not None
            and earlier.doc_date.year == later.doc_date.year
            and later.doc_date > earlier.doc_date
            and earlier.ytd_gross is not None
            and later.ytd_gross is not None
            and later.ytd_gross + Decimal("0.01") < earlier.ytd_gross
        ):
            findings.append(
                FraudFinding(
                    detector="cross_document",
                    tier=2,
                    code="CROSS_DOC_CHRONOLOGY_CONFLICT",
                    severity="high",
                    title="Payslip YTD gross regressed chronologically within the same year",
                    detail=(
                        f"[{earlier.label} ({earlier.doc_date.isoformat()}) -> "
                        f"{later.label} ({later.doc_date.isoformat()})] ytd_gross decreased "
                        f"from {earlier.ytd_gross} to {later.ytd_gross}."
                    ),
                    signal_class="corroborating",
                    signal_family="cross_document",
                    confidence=0.90,
                    field_path=f"{later.label}.ytd_gross",
                    evidence_data={
                        "kind": "cross_doc_chronology_conflict",
                        "conflict_type": "payslip_ytd_regression",
                        "earlier_doc": earlier.label,
                        "earlier_date": earlier.doc_date.isoformat(),
                        "earlier_ytd_gross": str(earlier.ytd_gross),
                        "later_doc": later.label,
                        "later_date": later.doc_date.isoformat(),
                        "later_ytd_gross": str(later.ytd_gross),
                    },
                )
            )

    return findings
