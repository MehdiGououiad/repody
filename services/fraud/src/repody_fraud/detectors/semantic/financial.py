"""Tier-2 semantic financial arithmetic & calendar sanity checks (invoices, payslips, dates)."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from repody_common.contracts import FraudFinding
from repody_fraud.schemas.policy import FraudPolicy

_DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%Y%m%d", "%m/%d/%Y")
_ISO_DATE_RE = re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$")
_DMY_OR_MDY_RE = re.compile(r"^(\d{1,2})[-/](\d{1,2})[-/](\d{4})$")

# Known statutory VAT rates (percent) for common EU/UK jurisdictions; 0% is always allowed (exempt).
_STATUTORY_VAT_RATES: dict[str, set[Decimal]] = {
    "FR": {Decimal("0"), Decimal("2.1"), Decimal("5.5"), Decimal("10"), Decimal("20")},
    "DE": {Decimal("0"), Decimal("7"), Decimal("19")},
    "ES": {Decimal("0"), Decimal("4"), Decimal("10"), Decimal("21")},
    "IT": {Decimal("0"), Decimal("4"), Decimal("5"), Decimal("10"), Decimal("22")},
    "BE": {Decimal("0"), Decimal("6"), Decimal("12"), Decimal("21")},
    "NL": {Decimal("0"), Decimal("9"), Decimal("21")},
    "LU": {Decimal("0"), Decimal("3"), Decimal("8"), Decimal("14"), Decimal("17")},
    "PT": {Decimal("0"), Decimal("6"), Decimal("13"), Decimal("23")},
    "GB": {Decimal("0"), Decimal("5"), Decimal("20")},
    "UK": {Decimal("0"), Decimal("5"), Decimal("20")},
}

_DATE_FIELD_TOKENS = (
    "date",
    "dob",
    "issued",
    "expiry",
    "expiration",
    "period_start",
    "period_end",
)

_CREDIT_NOTE_TYPES = frozenset(
    {"credit_note", "creditnote", "avoir", "gutschrift", "nota_de_credito", "nota_credito"}
)


def to_decimal(val: Any) -> Decimal | None:
    """Parse numeric values, currency-formatted strings, and accounting negatives to ``Decimal``."""
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, Decimal):
        return val if val.is_finite() else None
    if isinstance(val, int | float):
        dec = Decimal(str(val))
        return dec if dec.is_finite() else None
    if not isinstance(val, str):
        return None

    raw = val.strip()
    if not raw:
        return None
    accounting_negative = raw.startswith("(") and raw.endswith(")")
    if accounting_negative:
        raw = raw[1:-1].strip()

    cleaned = re.sub(r"[^\d,.\-]", "", raw)
    if not cleaned or cleaned in ("-", ".", ","):
        return None

    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        if cleaned.count(",") > 1:
            cleaned = cleaned.replace(",", "")
        else:
            before, after = cleaned.split(",", 1)
            unsigned_before = before.lstrip("-")
            if len(after) == 3 and unsigned_before and not unsigned_before.startswith("0"):
                cleaned = f"{before}{after}"
            else:
                cleaned = f"{before}.{after}"

    try:
        parsed = Decimal(cleaned)
    except InvalidOperation:
        return None
    if not parsed.is_finite():
        return None
    return -abs(parsed) if accounting_negative else parsed


def detect_impossible_date(val: Any) -> str | None:
    """Return a diagnostic message if ``val`` looks like a calendar date with invalid month/day."""
    if not isinstance(val, str):
        return None
    text = val.strip()
    if not text:
        return None

    iso_match = _ISO_DATE_RE.match(text)
    if iso_match:
        year, month, day = (int(iso_match.group(i)) for i in (1, 2, 3))
        try:
            date(year, month, day)
            return None
        except ValueError as exc:
            return f"Impossible calendar date '{text}': {exc}."

    dmy_match = _DMY_OR_MDY_RE.match(text)
    if dmy_match:
        part1, part2, year = (int(dmy_match.group(i)) for i in (1, 2, 3))
        valid_dmy = _is_valid_ymd(year, part2, part1)
        valid_mdy = _is_valid_ymd(year, part1, part2)
        if not valid_dmy and not valid_mdy:
            return f"Impossible calendar date '{text}'."
    return None


def _is_valid_ymd(year: int, month: int, day: int) -> bool:
    try:
        date(year, month, day)
        return True
    except ValueError:
        return False


def parse_date(val: Any) -> date | None:
    """Parse ISO or common regional date strings into ``datetime.date``."""
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if not isinstance(val, str):
        return None
    text = val.strip()
    if not text:
        return None
    if "T" in text:
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
        except ValueError:
            pass
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=UTC).date()
        except ValueError:
            continue
    return None


def first_field(mapping: dict[str, Any], candidates: tuple[str, ...]) -> Any:
    """Return the first non-None value matching any candidate key (case-insensitive)."""
    _, value = first_field_with_key(mapping, candidates)
    return value


def first_field_with_key(
    mapping: dict[str, Any], candidates: tuple[str, ...]
) -> tuple[str | None, Any]:
    """Return ``(original_key, value)`` for the first non-None matching candidate."""
    lowered = {k.lower(): (k, v) for k, v in mapping.items()}
    for name in candidates:
        if name in lowered and lowered[name][1] is not None:
            return lowered[name]
    return None, None


def _parse_rate_fraction(raw: Any) -> Decimal | None:
    """Parse a percentage or ratio (e.g., ``20``, ``'20%'``, ``0.20``) into a fraction in [0, 1+]."""
    dec = to_decimal(raw)
    if dec is None:
        return None
    if isinstance(raw, str) and "%" in raw:
        return dec / Decimal("100")
    if dec > Decimal("1"):
        return dec / Decimal("100")
    return dec


def _parse_rate_percent(raw: Any) -> Decimal | None:
    """Parse a VAT rate into percent units (e.g., ``0.20`` -> ``20``, ``'20%'`` -> ``20``)."""
    dec = to_decimal(raw)
    if dec is None:
        return None
    if isinstance(raw, str) and "%" in raw:
        return dec
    if Decimal("0") < dec <= Decimal("1"):
        return dec * Decimal("100")
    return dec


def _is_credit_note(doc_name: str, fields: dict[str, Any]) -> bool:
    if fields.get("is_credit_note") is True:
        return True
    raw_type = str(
        first_field(fields, ("invoice_type", "document_subtype", "subtype", "type")) or ""
    ).strip()
    normalized = raw_type.lower().replace("-", "_").replace(" ", "_")
    if normalized in _CREDIT_NOTE_TYPES:
        return True
    name_norm = doc_name.lower().replace("-", "_").replace(" ", "_")
    return any(tok in name_norm for tok in ("credit_note", "avoir", "gutschrift"))


def _check_line_item_formulas(
    doc_name: str, raw_items: list[Any]
) -> tuple[list[FraudFinding], list[Decimal]]:
    findings: list[FraudFinding] = []
    item_amounts: list[Decimal] = []

    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            continue
        line_total = to_decimal(first_field(item, ("total", "amount", "line_total", "net_total")))
        if line_total is not None:
            item_amounts.append(line_total)

        qty = to_decimal(first_field(item, ("quantity", "qty", "units")))
        unit_price = to_decimal(first_field(item, ("unit_price", "price", "rate", "unit_cost")))
        if qty is None or unit_price is None or line_total is None:
            continue

        gross_line = qty * unit_price
        disc_pct_key, disc_pct_raw = first_field_with_key(
            item, ("discount_rate", "discount_pct", "discount_percent")
        )
        disc_amt = to_decimal(first_field(item, ("discount_amount", "discount_value")))
        disc_key, disc_raw = first_field_with_key(item, ("discount",))

        expected_candidates: list[Decimal] = []
        if disc_pct_key is not None:
            rate = _parse_rate_fraction(disc_pct_raw)
            if rate is not None:
                expected_candidates.append(gross_line * (Decimal("1") - rate))
        elif disc_amt is not None:
            expected_candidates.append(gross_line - disc_amt)
        elif disc_key is not None and disc_raw is not None:
            d_val = to_decimal(disc_raw)
            if d_val is not None:
                if isinstance(disc_raw, str) and "%" in disc_raw:
                    expected_candidates.append(gross_line * (Decimal("1") - d_val / Decimal("100")))
                elif Decimal("0") <= d_val < Decimal("1"):
                    expected_candidates.append(gross_line * (Decimal("1") - d_val))
                else:
                    expected_candidates.append(gross_line - d_val)
                    if Decimal("0") <= d_val <= Decimal("100"):
                        expected_candidates.append(
                            gross_line * (Decimal("1") - d_val / Decimal("100"))
                        )
        else:
            expected_candidates.append(gross_line)

        if not expected_candidates:
            continue

        best_expected = min(
            expected_candidates, key=lambda exp, target=line_total: abs(exp - target)
        )
        diff = abs(best_expected - line_total)
        if diff > Decimal("0.02"):
            findings.append(
                FraudFinding(
                    detector="financial_math",
                    tier=2,
                    code="MATH_LINE_ITEM_MISMATCH",
                    severity="high",
                    title="Invoice line-item calculation mismatch",
                    detail=(
                        f"[{doc_name}.line_items[{idx}]] qty({qty}) * unit_price({unit_price}) "
                        f"with discount expected {best_expected:.2f} != stated {line_total:.2f}."
                    ),
                    signal_class="corroborating",
                    signal_family="financial_math",
                    confidence=0.88,
                    field_path=f"{doc_name}.line_items[{idx}]",
                    evidence_data={
                        "kind": "line_item_math_diff",
                        "row_index": idx,
                        "quantity": str(qty),
                        "unit_price": str(unit_price),
                        "expected": str(best_expected.quantize(Decimal("0.01"))),
                        "stated": str(line_total),
                        "diff": str(diff.quantize(Decimal("0.01"))),
                    },
                )
            )

    return findings, item_amounts


def _check_vat_buckets(
    doc_name: str,
    fields: dict[str, Any],
    subtotal: Decimal | None,
    tax: Decimal | None,
) -> list[FraudFinding]:
    raw_buckets = first_field(
        fields, ("vat_breakdown", "tax_breakdown", "vat_buckets", "tax_lines")
    )
    if not isinstance(raw_buckets, list) or not raw_buckets:
        return []

    findings: list[FraudFinding] = []
    bucket_mismatches: list[dict[str, Any]] = []
    base_sum = Decimal("0")
    tax_sum = Decimal("0")
    bases_counted = 0
    taxes_counted = 0

    for idx, bucket in enumerate(raw_buckets):
        if not isinstance(bucket, dict):
            continue
        base = to_decimal(first_field(bucket, ("base", "net", "taxable_amount", "subtotal")))
        rate_raw = first_field(bucket, ("rate", "vat_rate", "tax_rate"))
        rate = _parse_rate_fraction(rate_raw)
        b_tax = to_decimal(first_field(bucket, ("tax", "vat", "tax_amount", "vat_amount")))
        if base is not None:
            base_sum += base
            bases_counted += 1
        if b_tax is not None:
            tax_sum += b_tax
            taxes_counted += 1
        if base is not None and rate is not None and b_tax is not None:
            expected_tax = base * rate
            if abs(expected_tax - b_tax) > Decimal("0.02"):
                bucket_mismatches.append(
                    {
                        "bucket_index": idx,
                        "base": str(base),
                        "rate": str(rate),
                        "expected_tax": str(expected_tax.quantize(Decimal("0.01"))),
                        "stated_tax": str(b_tax),
                    }
                )

    if bucket_mismatches:
        findings.append(
            FraudFinding(
                detector="financial_math",
                tier=2,
                code="MATH_VAT_BUCKET_MISMATCH",
                severity="high",
                title="Multi-rate VAT bucket calculation mismatch",
                detail=(
                    f"[{doc_name}.vat_breakdown] {len(bucket_mismatches)} VAT bucket(s) "
                    f"violate base * rate == tax_amount."
                ),
                signal_class="corroborating",
                signal_family="financial_math",
                confidence=0.88,
                field_path=f"{doc_name}.vat_breakdown",
                evidence_data={
                    "kind": "vat_bucket_diff",
                    "bucket_mismatches": bucket_mismatches,
                },
            )
        )

    if (
        subtotal is not None
        and bases_counted == len(raw_buckets)
        and abs(base_sum - subtotal) > Decimal("0.05")
    ):
        findings.append(
            FraudFinding(
                detector="financial_math",
                tier=2,
                code="MATH_VAT_BUCKET_MISMATCH",
                severity="high",
                title="VAT bucket taxable bases do not sum to invoice subtotal",
                detail=f"[{doc_name}.vat_breakdown] sum(bases)={base_sum} != subtotal({subtotal}).",
                signal_class="corroborating",
                signal_family="financial_math",
                confidence=0.88,
                field_path=f"{doc_name}.vat_breakdown",
                evidence_data={
                    "kind": "vat_bucket_sum_diff",
                    "component": "base",
                    "bucket_sum": str(base_sum),
                    "stated": str(subtotal),
                },
            )
        )

    if (
        tax is not None
        and taxes_counted == len(raw_buckets)
        and abs(tax_sum - tax) > Decimal("0.05")
    ):
        findings.append(
            FraudFinding(
                detector="financial_math",
                tier=2,
                code="MATH_VAT_BUCKET_MISMATCH",
                severity="high",
                title="VAT bucket tax amounts do not sum to invoice total tax",
                detail=f"[{doc_name}.vat_breakdown] sum(taxes)={tax_sum} != tax({tax}).",
                signal_class="corroborating",
                signal_family="financial_math",
                confidence=0.88,
                field_path=f"{doc_name}.vat_breakdown",
                evidence_data={
                    "kind": "vat_bucket_sum_diff",
                    "component": "tax",
                    "bucket_sum": str(tax_sum),
                    "stated": str(tax),
                },
            )
        )

    return findings


def _check_statutory_vat_sanity(
    doc_name: str,
    fields: dict[str, Any],
    subtotal: Decimal | None,
    tax: Decimal | None,
) -> list[FraudFinding]:
    findings: list[FraudFinding] = []
    explicit_rate_raw = first_field(fields, ("vat_rate", "tax_rate", "tva_rate"))
    explicit_pct = _parse_rate_percent(explicit_rate_raw)

    if explicit_pct is not None:
        if explicit_pct < Decimal("0") or explicit_pct > Decimal("32"):
            findings.append(
                FraudFinding(
                    detector="financial_math",
                    tier=2,
                    code="VAT_RATE_IMPLAUSIBLE",
                    severity="medium",
                    title="Implausible declared VAT/tax rate",
                    detail=f"[{doc_name}.vat_rate] Declared VAT rate {explicit_pct}% is outside statutory range [0%, 32%].",
                    signal_class="corroborating",
                    signal_family="financial_math",
                    confidence=0.78,
                    field_path=f"{doc_name}.vat_rate",
                    evidence_data={
                        "kind": "vat_rate_sanity",
                        "declared_rate_pct": str(explicit_pct),
                    },
                )
            )
        else:
            country = (
                str(first_field(fields, ("country", "country_code", "issuer_country")) or "")
                .strip()
                .upper()
            )
            if (
                country in _STATUTORY_VAT_RATES
                and explicit_pct not in _STATUTORY_VAT_RATES[country]
            ):
                findings.append(
                    FraudFinding(
                        detector="financial_math",
                        tier=2,
                        code="VAT_RATE_NON_STATUTORY",
                        severity="low",
                        title="VAT rate does not match jurisdiction statutory schedule",
                        detail=(
                            f"[{doc_name}.vat_rate] {explicit_pct}% is not a standard statutory VAT rate "
                            f"for {country} ({sorted(str(r) for r in _STATUTORY_VAT_RATES[country])})."
                        ),
                        signal_class="contextual",
                        signal_family="financial_math",
                        confidence=0.60,
                        field_path=f"{doc_name}.vat_rate",
                        evidence_data={
                            "kind": "vat_rate_non_statutory",
                            "country": country,
                            "declared_rate_pct": str(explicit_pct),
                        },
                    )
                )
        return findings

    if subtotal is not None and tax is not None and subtotal != 0:
        same_sign = (subtotal > 0 and tax >= 0) or (subtotal < 0 and tax <= 0)
        if same_sign:
            effective_pct = (abs(tax) / abs(subtotal)) * Decimal("100")
            if effective_pct > Decimal("32"):
                findings.append(
                    FraudFinding(
                        detector="financial_math",
                        tier=2,
                        code="VAT_RATE_IMPLAUSIBLE",
                        severity="medium",
                        title="Implausible effective VAT/tax rate",
                        detail=(
                            f"[{doc_name}.tax] Effective tax rate {effective_pct:.2f}% "
                            f"(tax={tax} / subtotal={subtotal}) exceeds statutory range."
                        ),
                        signal_class="corroborating",
                        signal_family="financial_math",
                        confidence=0.78,
                        field_path=f"{doc_name}.tax",
                        evidence_data={
                            "kind": "vat_rate_sanity",
                            "effective_rate_pct": str(effective_pct.quantize(Decimal("0.01"))),
                            "subtotal": str(subtotal),
                            "tax": str(tax),
                        },
                    )
                )

    return findings


def _check_credit_note_signs(
    doc_name: str,
    fields: dict[str, Any],
    subtotal: Decimal | None,
    tax: Decimal | None,
    total: Decimal | None,
    item_amounts: list[Decimal],
) -> list[FraudFinding]:
    is_cn = _is_credit_note(doc_name, fields)
    incoherent_reason: str | None = None

    if (
        subtotal is not None
        and total is not None
        and ((subtotal < 0 < total) or (total < 0 < subtotal))
    ):
        incoherent_reason = f"subtotal ({subtotal}) and total ({total}) have conflicting signs"
    elif (
        subtotal is not None
        and tax is not None
        and abs(tax) > Decimal("0.01")
        and ((subtotal < 0 < tax) or (tax < 0 < subtotal))
    ):
        incoherent_reason = f"subtotal ({subtotal}) and tax ({tax}) have conflicting signs"
    elif is_cn and total is not None and item_amounts:
        all_neg = all(a < 0 for a in item_amounts)
        all_pos = all(a > 0 for a in item_amounts)
        if (all_neg and total > 0) or (all_pos and total < 0):
            incoherent_reason = f"credit note line_items sign disagrees with total ({total})"

    if incoherent_reason is None:
        return []

    return [
        FraudFinding(
            detector="financial_math",
            tier=2,
            code="CREDIT_NOTE_SIGN_INCOHERENT",
            severity="high",
            title="Incoherent sign convention across invoice/credit-note amounts",
            detail=f"[{doc_name}] {incoherent_reason}.",
            signal_class="corroborating",
            signal_family="financial_math",
            confidence=0.85,
            field_path=f"{doc_name}.total",
            evidence_data={
                "kind": "sign_coherence_error",
                "is_credit_note": is_cn,
                "subtotal": str(subtotal) if subtotal is not None else None,
                "tax": str(tax) if tax is not None else None,
                "total": str(total) if total is not None else None,
                "reason": incoherent_reason,
            },
        )
    ]


def analyze_invoice(doc_name: str, fields: dict[str, Any]) -> list[FraudFinding]:
    """Verify invoice line-item arithmetic, totals, multi-rate VAT buckets, and sign coherence."""
    findings: list[FraudFinding] = []
    subtotal = to_decimal(first_field(fields, ("subtotal", "amount_ht", "net_amount")))
    tax = to_decimal(first_field(fields, ("tax", "tva", "vat", "tax_amount", "vat_amount")))
    discount = to_decimal(first_field(fields, ("discount", "discount_amount", "invoice_discount")))
    shipping = to_decimal(first_field(fields, ("shipping", "shipping_amount", "delivery_fee")))
    total = to_decimal(first_field(fields, ("total", "total_amount", "amount_ttc", "gross_amount")))

    if subtotal is not None and total is not None and (tax is not None or discount is not None):
        effective_tax = tax if tax is not None else Decimal("0")
        effective_disc = discount if discount is not None else Decimal("0")
        effective_ship = shipping if shipping is not None else Decimal("0")
        expected_total = subtotal + effective_tax - effective_disc + effective_ship
        if abs(expected_total - total) > Decimal("0.02"):
            findings.append(
                FraudFinding(
                    detector="financial_math",
                    tier=2,
                    code="MATH_TOTAL_MISMATCH",
                    severity="high",
                    title="Invoice arithmetic discrepancy (subtotal + tax - discount != total)",
                    detail=(
                        f"[{doc_name}] {subtotal} + {effective_tax} - {effective_disc} "
                        f"!= {total} (expected {expected_total})."
                    ),
                    signal_class="corroborating",
                    signal_family="financial_math",
                    confidence=0.90,
                    field_path=f"{doc_name}.total",
                    evidence_data={
                        "kind": "invoice_total_diff",
                        "subtotal": str(subtotal),
                        "tax": str(effective_tax),
                        "discount": str(effective_disc),
                        "shipping": str(effective_ship),
                        "expected_total": str(expected_total),
                        "stated_total": str(total),
                        "diff": str((total - expected_total).quantize(Decimal("0.01"))),
                    },
                )
            )

    raw_items = first_field(fields, ("line_items", "items", "lines"))
    item_amounts: list[Decimal] = []
    if isinstance(raw_items, list) and raw_items:
        item_findings, item_amounts = _check_line_item_formulas(doc_name, raw_items)
        findings.extend(item_findings)
        target = subtotal if subtotal is not None else total
        if target is not None and len(item_amounts) == len(raw_items):
            line_sum = sum(item_amounts, Decimal("0"))
            if abs(line_sum - target) > Decimal("0.05"):
                findings.append(
                    FraudFinding(
                        detector="financial_math",
                        tier=2,
                        code="MATH_LINE_ITEMS_MISMATCH",
                        severity="high",
                        title="Line-item sum disagrees with invoice total/subtotal",
                        detail=f"[{doc_name}] sum(line_items)={line_sum} != {target}.",
                        signal_class="corroborating",
                        signal_family="financial_math",
                        confidence=0.88,
                        field_path=f"{doc_name}.line_items",
                        evidence_data={
                            "kind": "line_items_sum_diff",
                            "line_sum": str(line_sum),
                            "target": str(target),
                            "diff": str((line_sum - target).quantize(Decimal("0.01"))),
                        },
                    )
                )

    findings.extend(_check_vat_buckets(doc_name, fields, subtotal, tax))
    findings.extend(_check_statutory_vat_sanity(doc_name, fields, subtotal, tax))
    findings.extend(_check_credit_note_signs(doc_name, fields, subtotal, tax, total, item_amounts))
    return findings


def _sum_deductions(raw_deductions: Any) -> Decimal | None:
    """Sum deductions supplied as a list of dicts/numbers, a dict of amounts, or a scalar."""
    if raw_deductions is None:
        return None
    if isinstance(raw_deductions, int | float | Decimal | str):
        val = to_decimal(raw_deductions)
        return abs(val) if val is not None else None
    if isinstance(raw_deductions, dict):
        vals = [v for v in (to_decimal(x) for x in raw_deductions.values()) if v is not None]
        if not vals:
            return None
        return sum((abs(v) for v in vals), Decimal("0"))
    if isinstance(raw_deductions, list):
        vals: list[Decimal] = []
        for entry in raw_deductions:
            if isinstance(entry, dict):
                amt = to_decimal(
                    first_field(entry, ("amount", "value", "total", "employee_amount"))
                )
                if amt is not None:
                    vals.append(amt)
            else:
                amt = to_decimal(entry)
                if amt is not None:
                    vals.append(amt)
        if not vals:
            return None
        if all(v <= 0 for v in vals):
            return sum((abs(v) for v in vals), Decimal("0"))
        return sum(vals, Decimal("0"))
    return None


def analyze_payslip(doc_name: str, fields: dict[str, Any]) -> list[FraudFinding]:
    """Verify payslip gross/net/deductions math, earnings sum, YTD monotonicity, and ratio bounds."""
    findings: list[FraudFinding] = []
    gross_pay = to_decimal(first_field(fields, ("gross_pay", "gross_salary", "salaire_brut")))
    net_pay = to_decimal(
        first_field(fields, ("net_pay", "net_salary", "net_a_payer", "salaire_net"))
    )
    base_salary = to_decimal(
        first_field(fields, ("base_salary", "basic_pay", "base_pay", "salaire_de_base"))
    )
    overtime = to_decimal(
        first_field(fields, ("overtime", "overtime_pay", "heures_supplementaires"))
    )
    bonuses = to_decimal(first_field(fields, ("bonuses", "bonus", "primes")))
    allowances = to_decimal(first_field(fields, ("allowances", "commissions", "other_earnings")))
    raw_deductions = first_field(fields, ("deductions", "withholdings", "cotisations"))
    total_deductions = to_decimal(first_field(fields, ("total_deductions", "deductions_total")))
    ytd_gross = to_decimal(first_field(fields, ("ytd_gross", "cumul_brut", "gross_ytd")))
    ytd_net = to_decimal(first_field(fields, ("ytd_net", "cumul_net", "net_ytd")))

    if (
        gross_pay is None
        and net_pay is None
        and base_salary is None
        and ytd_gross is None
        and ytd_net is None
    ):
        return []

    # 1. base_salary + overtime + bonuses (+ allowances) == gross_pay
    if base_salary is not None and gross_pay is not None:
        has_components = any(x is not None for x in (overtime, bonuses, allowances))
        expected_gross = (
            base_salary
            + (overtime or Decimal("0"))
            + (bonuses or Decimal("0"))
            + (allowances or Decimal("0"))
        )
        if has_components and abs(expected_gross - gross_pay) > Decimal("0.02"):
            findings.append(
                FraudFinding(
                    detector="financial_math",
                    tier=2,
                    code="PAYSLIP_MATH_MISMATCH",
                    severity="high",
                    title="Payslip earnings components do not sum to gross pay",
                    detail=(
                        f"[{doc_name}] base({base_salary}) + overtime({overtime or 0}) + "
                        f"bonuses({bonuses or 0}) = {expected_gross} != gross_pay({gross_pay})."
                    ),
                    signal_class="corroborating",
                    signal_family="financial_math",
                    confidence=0.90,
                    field_path=f"{doc_name}.gross_pay",
                    evidence_data={
                        "kind": "payslip_math_diff",
                        "check": "earnings_to_gross",
                        "expected_gross": str(expected_gross),
                        "stated_gross": str(gross_pay),
                        "diff": str((gross_pay - expected_gross).quantize(Decimal("0.01"))),
                    },
                )
            )
        elif (
            not has_components
            and base_salary > gross_pay + Decimal("0.02")
            and first_field(fields, ("unpaid_leave", "absences", "unpaid_absence")) is None
        ):
            findings.append(
                FraudFinding(
                    detector="financial_math",
                    tier=2,
                    code="PAYSLIP_MATH_MISMATCH",
                    severity="high",
                    title="Payslip base salary exceeds stated gross pay without absence adjustment",
                    detail=f"[{doc_name}] base_salary({base_salary}) > gross_pay({gross_pay}).",
                    signal_class="corroborating",
                    signal_family="financial_math",
                    confidence=0.85,
                    field_path=f"{doc_name}.gross_pay",
                    evidence_data={
                        "kind": "payslip_math_diff",
                        "check": "base_exceeds_gross",
                        "base_salary": str(base_salary),
                        "gross_pay": str(gross_pay),
                    },
                )
            )

    # 2. gross_pay - sum(deductions) == net_pay
    itemized_ded = _sum_deductions(raw_deductions)
    if (
        itemized_ded is not None
        and total_deductions is not None
        and abs(itemized_ded - abs(total_deductions)) > Decimal("0.02")
    ):
        findings.append(
            FraudFinding(
                detector="financial_math",
                tier=2,
                code="PAYSLIP_MATH_MISMATCH",
                severity="high",
                title="Itemized payslip deductions disagree with total deductions",
                detail=(
                    f"[{doc_name}] sum(deductions)={itemized_ded} != "
                    f"total_deductions({abs(total_deductions)})."
                ),
                signal_class="corroborating",
                signal_family="financial_math",
                confidence=0.90,
                field_path=f"{doc_name}.deductions",
                evidence_data={
                    "kind": "payslip_math_diff",
                    "check": "deductions_sum",
                    "itemized_deductions": str(itemized_ded),
                    "total_deductions": str(abs(total_deductions)),
                },
            )
        )

    effective_ded = (
        itemized_ded
        if itemized_ded is not None
        else (abs(total_deductions) if total_deductions is not None else None)
    )
    if gross_pay is not None and net_pay is not None:
        if effective_ded is not None:
            expected_net = gross_pay - effective_ded
            if abs(expected_net - net_pay) > Decimal("0.02"):
                findings.append(
                    FraudFinding(
                        detector="financial_math",
                        tier=2,
                        code="PAYSLIP_MATH_MISMATCH",
                        severity="high",
                        title="Payslip gross minus deductions disagrees with net pay",
                        detail=(
                            f"[{doc_name}] gross({gross_pay}) - deductions({effective_ded}) = "
                            f"{expected_net} != net_pay({net_pay})."
                        ),
                        signal_class="corroborating",
                        signal_family="financial_math",
                        confidence=0.92,
                        field_path=f"{doc_name}.net_pay",
                        evidence_data={
                            "kind": "payslip_math_diff",
                            "check": "gross_minus_deductions",
                            "gross_pay": str(gross_pay),
                            "deductions": str(effective_ded),
                            "expected_net": str(expected_net),
                            "stated_net": str(net_pay),
                            "diff": str((net_pay - expected_net).quantize(Decimal("0.01"))),
                        },
                    )
                )
        if net_pay > gross_pay + Decimal("0.02"):
            findings.append(
                FraudFinding(
                    detector="financial_math",
                    tier=2,
                    code="PAYSLIP_MATH_MISMATCH",
                    severity="high",
                    title="Payslip net pay exceeds gross pay",
                    detail=f"[{doc_name}] net_pay({net_pay}) > gross_pay({gross_pay}).",
                    signal_class="corroborating",
                    signal_family="financial_math",
                    confidence=0.92,
                    field_path=f"{doc_name}.net_pay",
                    evidence_data={
                        "kind": "payslip_math_diff",
                        "check": "net_exceeds_gross",
                        "gross_pay": str(gross_pay),
                        "net_pay": str(net_pay),
                    },
                )
            )
        elif (
            gross_pay >= Decimal("1000")
            and net_pay >= Decimal("0")
            and not fields.get("tax_exempt")
        ):
            deduction_ratio = (gross_pay - net_pay) / gross_pay
            if deduction_ratio < Decimal("0.01") or deduction_ratio > Decimal("0.65"):
                findings.append(
                    FraudFinding(
                        detector="financial_math",
                        tier=2,
                        code="PAYSLIP_MATH_MISMATCH",
                        severity="medium",
                        title="Payslip statutory deduction ratio outside plausible bounds",
                        detail=(
                            f"[{doc_name}] Effective deduction ratio "
                            f"{deduction_ratio * Decimal('100'):.1f}% is outside [1%, 65%]."
                        ),
                        signal_class="corroborating",
                        signal_family="financial_math",
                        confidence=0.72,
                        field_path=f"{doc_name}.deductions",
                        evidence_data={
                            "kind": "payslip_deduction_ratio",
                            "gross_pay": str(gross_pay),
                            "net_pay": str(net_pay),
                            "deduction_ratio": str(deduction_ratio.quantize(Decimal("0.0001"))),
                        },
                    )
                )

    # 3. YTD monotonicity
    if ytd_gross is not None and gross_pay is not None and ytd_gross + Decimal("0.01") < gross_pay:
        findings.append(
            FraudFinding(
                detector="financial_math",
                tier=2,
                code="PAYSLIP_MATH_MISMATCH",
                severity="high",
                title="Payslip YTD gross is lower than current period gross pay",
                detail=f"[{doc_name}] ytd_gross({ytd_gross}) < current_gross({gross_pay}).",
                signal_class="corroborating",
                signal_family="financial_math",
                confidence=0.90,
                field_path=f"{doc_name}.ytd_gross",
                evidence_data={
                    "kind": "payslip_ytd_diff",
                    "check": "ytd_gross_lt_current",
                    "ytd_gross": str(ytd_gross),
                    "current_gross": str(gross_pay),
                },
            )
        )
    if ytd_net is not None and ytd_gross is not None and ytd_net > ytd_gross + Decimal("0.01"):
        findings.append(
            FraudFinding(
                detector="financial_math",
                tier=2,
                code="PAYSLIP_MATH_MISMATCH",
                severity="high",
                title="Payslip YTD net exceeds YTD gross",
                detail=f"[{doc_name}] ytd_net({ytd_net}) > ytd_gross({ytd_gross}).",
                signal_class="corroborating",
                signal_family="financial_math",
                confidence=0.90,
                field_path=f"{doc_name}.ytd_net",
                evidence_data={
                    "kind": "payslip_ytd_diff",
                    "check": "ytd_net_gt_ytd_gross",
                    "ytd_net": str(ytd_net),
                    "ytd_gross": str(ytd_gross),
                },
            )
        )
    if (
        ytd_net is not None
        and net_pay is not None
        and net_pay > 0
        and ytd_net + Decimal("0.01") < net_pay
    ):
        findings.append(
            FraudFinding(
                detector="financial_math",
                tier=2,
                code="PAYSLIP_MATH_MISMATCH",
                severity="high",
                title="Payslip YTD net is lower than current period net pay",
                detail=f"[{doc_name}] ytd_net({ytd_net}) < current_net({net_pay}).",
                signal_class="corroborating",
                signal_family="financial_math",
                confidence=0.90,
                field_path=f"{doc_name}.ytd_net",
                evidence_data={
                    "kind": "payslip_ytd_diff",
                    "check": "ytd_net_lt_current",
                    "ytd_net": str(ytd_net),
                    "current_net": str(net_pay),
                },
            )
        )

    return findings


def analyze_dates(
    doc_name: str,
    fields: dict[str, Any],
    *,
    reference_date: date | None = None,
) -> list[FraudFinding]:
    """Check impossible calendar dates, future issue dates, and date chronology errors."""
    findings: list[FraudFinding] = []
    today = reference_date or datetime.now(UTC).date()
    future_cutoff = today + timedelta(days=2)

    for key, val in fields.items():
        k_lower = key.lower()
        if any(tok in k_lower for tok in _DATE_FIELD_TOKENS):
            impossible_msg = detect_impossible_date(val)
            if impossible_msg is not None:
                findings.append(
                    FraudFinding(
                        detector="financial_math",
                        tier=2,
                        code="IMPOSSIBLE_CALENDAR_DATE",
                        severity="critical",
                        title="Document contains a non-existent calendar date",
                        detail=f"[{doc_name}.{key}] {impossible_msg}",
                        signal_class="hard",
                        signal_family="date_logic",
                        confidence=0.96,
                        field_path=f"{doc_name}.{key}",
                        evidence_data={"kind": "impossible_date", "raw_value": str(val)},
                    )
                )

    issue_candidates = (
        "invoice_date",
        "issue_date",
        "statement_date",
        "pay_date",
        "payslip_date",
        "date",
    )
    lowered_fields = {k.lower(): (k, v) for k, v in fields.items()}
    issue_key: str | None = None
    issue_dt: date | None = None
    for cand in issue_candidates:
        if cand in lowered_fields:
            orig_key, raw_val = lowered_fields[cand]
            parsed_cand = parse_date(raw_val)
            if parsed_cand is not None:
                if issue_dt is None:
                    issue_key, issue_dt = orig_key, parsed_cand
                if parsed_cand > future_cutoff:
                    findings.append(
                        FraudFinding(
                            detector="financial_math",
                            tier=2,
                            code="FUTURE_ISSUE_DATE",
                            severity="medium",
                            title="Document issue date is in the future",
                            detail=(
                                f"[{doc_name}.{orig_key}] {parsed_cand.isoformat()} "
                                f"is after {today.isoformat()}."
                            ),
                            signal_class="corroborating",
                            signal_family="date_logic",
                            confidence=0.80,
                            field_path=f"{doc_name}.{orig_key}",
                            evidence_data={
                                "kind": "future_issue_date",
                                "issue_date": parsed_cand.isoformat(),
                                "reference_date": today.isoformat(),
                            },
                        )
                    )

    due_dt = parse_date(first_field(fields, ("due_date", "payment_due_date")))
    if issue_dt is not None and due_dt is not None and due_dt < issue_dt:
        findings.append(
            FraudFinding(
                detector="financial_math",
                tier=2,
                code="DATE_CHRONOLOGY_ERROR",
                severity="high",
                title="Due date precedes invoice issue date",
                detail=f"[{doc_name}] due_date ({due_dt}) < issue_date ({issue_dt}).",
                signal_class="corroborating",
                signal_family="date_logic",
                confidence=0.88,
                field_path=f"{doc_name}.due_date",
                evidence_data={
                    "kind": "date_chronology_error",
                    "issue_date": issue_dt.isoformat(),
                    "due_date": due_dt.isoformat(),
                },
            )
        )

    birth_dt = parse_date(first_field(fields, ("birth_date", "date_of_birth", "dob")))
    expiry_dt = parse_date(first_field(fields, ("expiry_date", "expiration_date")))
    if birth_dt is not None and expiry_dt is not None and expiry_dt <= birth_dt:
        findings.append(
            FraudFinding(
                detector="financial_math",
                tier=2,
                code="ID_DATE_CHRONOLOGY_ERROR",
                severity="critical",
                title="ID expiry date is not after date of birth",
                detail=f"[{doc_name}] expiry_date ({expiry_dt}) <= birth_date ({birth_dt}).",
                signal_class="hard",
                signal_family="date_logic",
                confidence=0.96,
                field_path=f"{doc_name}.expiry_date",
                evidence_data={
                    "kind": "id_date_chronology_error",
                    "birth_date": birth_dt.isoformat(),
                    "expiry_date": expiry_dt.isoformat(),
                },
            )
        )

    if issue_dt is not None and expiry_dt is not None and expiry_dt <= issue_dt:
        findings.append(
            FraudFinding(
                detector="financial_math",
                tier=2,
                code="DATE_CHRONOLOGY_ERROR",
                severity="high",
                title="Expiry date is on or before document issue date",
                detail=f"[{doc_name}] expiry_date ({expiry_dt}) <= issue_date ({issue_dt}).",
                signal_class="corroborating",
                signal_family="date_logic",
                confidence=0.90,
                field_path=f"{doc_name}.expiry_date",
                evidence_data={
                    "kind": "date_chronology_error",
                    "issue_date": issue_dt.isoformat(),
                    "expiry_date": expiry_dt.isoformat(),
                },
            )
        )

    if birth_dt is not None and issue_dt is not None and issue_dt < birth_dt:
        findings.append(
            FraudFinding(
                detector="financial_math",
                tier=2,
                code="ID_DATE_CHRONOLOGY_ERROR",
                severity="critical",
                title="Document issue date precedes holder date of birth",
                detail=f"[{doc_name}] issue_date ({issue_dt}) < birth_date ({birth_dt}).",
                signal_class="hard",
                signal_family="date_logic",
                confidence=0.96,
                field_path=f"{doc_name}.{issue_key}",
                evidence_data={
                    "kind": "id_date_chronology_error",
                    "birth_date": birth_dt.isoformat(),
                    "issue_date": issue_dt.isoformat(),
                },
            )
        )

    period_start = parse_date(first_field(fields, ("pay_period_start", "period_start")))
    period_end = parse_date(first_field(fields, ("pay_period_end", "period_end")))
    if period_start is not None and period_end is not None and period_end < period_start:
        findings.append(
            FraudFinding(
                detector="financial_math",
                tier=2,
                code="DATE_CHRONOLOGY_ERROR",
                severity="high",
                title="Period end date precedes period start date",
                detail=f"[{doc_name}] period_end ({period_end}) < period_start ({period_start}).",
                signal_class="corroborating",
                signal_family="date_logic",
                confidence=0.88,
                field_path=f"{doc_name}.period_end",
                evidence_data={
                    "kind": "date_chronology_error",
                    "period_start": period_start.isoformat(),
                    "period_end": period_end.isoformat(),
                },
            )
        )

    return findings


def analyze_financial(
    doc_name: str,
    fields: dict[str, Any],
    *,
    document_type: str = "generic",
    policy: FraudPolicy | None = None,
    reference_date: date | None = None,
) -> list[FraudFinding]:
    """Run Tier-2 invoice, payslip, and calendar/date sanity checks on extracted fields."""
    _ = policy
    findings: list[FraudFinding] = []
    if document_type != "payslip":
        findings.extend(analyze_invoice(doc_name, fields))
    if document_type in ("payslip", "generic") or any(
        k.lower() in ("gross_pay", "net_pay", "salaire_brut", "salaire_net", "ytd_gross")
        for k in fields
    ):
        findings.extend(analyze_payslip(doc_name, fields))
    findings.extend(analyze_dates(doc_name, fields, reference_date=reference_date))
    return findings
