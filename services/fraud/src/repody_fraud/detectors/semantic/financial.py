"""Tier-2 semantic financial arithmetic & calendar sanity checks (invoices, payslips, dates)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Any

from babel import Locale, UnknownLocaleError
from babel.numbers import NumberFormatError, parse_decimal

from repody_common.contracts import FraudFinding
from repody_fraud.schemas.policy import FraudPolicy, locale_to_country_code

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%Y/%m/%d",
    "%Y%m%d",
    "%m/%d/%Y",
)
_US_DATE_FORMATS = (
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%m-%d-%Y",
    "%Y/%m/%d",
    "%Y%m%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
)
_ISO_DATE_RE = re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$")
_DMY_OR_MDY_RE = re.compile(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})$")
_DOT_GROUPED_INT_RE = re.compile(r"^-?\d{1,3}(?:\.\d{3})+$")
_NAMED_DMY_RE = re.compile(r"^(\d{1,2})\.?\s+([^\W\d_]+)\.?,?\s+(\d{4})$")
_NAMED_MDY_RE = re.compile(r"^([^\W\d_]+)\.?\s+(\d{1,2}),?\s+(\d{4})$")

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


def _normalize_decimal_separators(cleaned: str) -> str:
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            return cleaned.replace(".", "").replace(",", ".")
        return cleaned.replace(",", "")
    if "," not in cleaned:
        return cleaned
    if cleaned.count(",") > 1:
        return cleaned.replace(",", "")
    before, after = cleaned.split(",", 1)
    unsigned_before = before.lstrip("-")
    if len(after) == 3 and unsigned_before and not unsigned_before.startswith("0"):
        return f"{before}{after}"
    return f"{before}.{after}"


@lru_cache(maxsize=64)
def _parse_babel_locale(locale: str | None) -> Locale | None:
    if not locale:
        return None
    try:
        return Locale.parse(locale.replace("-", "_"))
    except (UnknownLocaleError, ValueError):
        return None


@lru_cache(maxsize=64)
def _month_name_map(locale: str | None) -> dict[str, int]:
    """Build a casefolded month-name lookup from CLDR data for ``locale`` and English."""
    names: dict[str, int] = {}
    locales = [loc for loc in (_parse_babel_locale("en"), _parse_babel_locale(locale)) if loc]
    for babel_loc in locales:
        for context in ("format", "stand-alone"):
            ctx_months = babel_loc.months.get(context, {})
            for width in ("wide", "abbreviated"):
                for month_num, label in ctx_months.get(width, {}).items():
                    key = str(label).strip().rstrip(".").casefold()
                    if key:
                        names[key] = int(month_num)
    return names


def _try_babel_decimal(raw: str, locale: str | None) -> Decimal | None:
    babel_locale = _parse_babel_locale(locale)
    if babel_locale is None:
        return None
    symbols = babel_locale.number_symbols.get("latn", {})
    group_sym = str(symbols.get("group") or "")
    decimal_sym = str(symbols.get("decimal") or "")
    candidate = re.sub(r"[^\d,.\-\s\u00a0\u202f]", "", raw).strip()
    if not candidate:
        return None
    if group_sym in ("\u202f", "\u00a0", " "):
        candidate = re.sub(r"[\s\u00a0\u202f]+", group_sym, candidate)
    else:
        candidate = re.sub(r"[\s\u00a0\u202f]+", "", candidate)
    if (
        decimal_sym == ","
        and group_sym != "."
        and "." in candidate
        and "," not in candidate
        and _DOT_GROUPED_INT_RE.fullmatch(candidate)
    ):
        return Decimal(candidate.replace(".", ""))
    try:
        parsed = parse_decimal(candidate, locale=babel_locale, strict=True)
    except NumberFormatError:
        return None
    return parsed if parsed.is_finite() else None


def _parse_decimal_string(val: str, *, locale: str | None = None) -> Decimal | None:
    raw = val.strip()
    if not raw:
        return None
    accounting_negative = raw.startswith("(") and raw.endswith(")")
    if accounting_negative:
        raw = raw[1:-1].strip()

    parsed = _try_babel_decimal(raw, locale)
    if parsed is None:
        cleaned = re.sub(r"[^\d,.\-]", "", raw)
        if not cleaned or cleaned in ("-", ".", ","):
            return None
        normalized = _normalize_decimal_separators(cleaned)
        try:
            parsed = Decimal(normalized)
        except InvalidOperation:
            return None
        if not parsed.is_finite():
            return None
    return -abs(parsed) if accounting_negative else parsed


def to_decimal(val: Any, *, locale: str | None = None) -> Decimal | None:
    """Parse numeric values, currency-formatted strings, and accounting negatives to ``Decimal``."""
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, Decimal):
        return val if val.is_finite() else None
    if isinstance(val, int | float):
        dec = Decimal(str(val))
        return dec if dec.is_finite() else None
    if isinstance(val, str):
        return _parse_decimal_string(val, locale=locale)
    return None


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


def _parse_named_month_date(text: str, *, locale: str | None = None) -> date | None:
    month_map = _month_name_map(locale)
    dmy = _NAMED_DMY_RE.match(text)
    if dmy:
        day, month_str, year = int(dmy.group(1)), dmy.group(2).casefold(), int(dmy.group(3))
        month = month_map.get(month_str)
        if month is not None and _is_valid_ymd(year, month, day):
            return date(year, month, day)
        return None
    mdy = _NAMED_MDY_RE.match(text)
    if mdy:
        month_str, day, year = mdy.group(1).casefold(), int(mdy.group(2)), int(mdy.group(3))
        month = month_map.get(month_str)
        if month is not None and _is_valid_ymd(year, month, day):
            return date(year, month, day)
    return None


def parse_date(val: Any, *, locale: str | None = None) -> date | None:
    """Parse ISO, regional numeric, and CLDR named-month date strings into ``datetime.date``."""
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
    formats = _US_DATE_FORMATS if locale_to_country_code(locale) == "US" else _DATE_FORMATS
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=UTC).date()
        except ValueError:
            continue
    return _parse_named_month_date(text, locale=locale)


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


def _generic_discount_candidates(gross_line: Decimal, disc_raw: Any) -> list[Decimal]:
    d_val = to_decimal(disc_raw)
    if d_val is None:
        return []
    if isinstance(disc_raw, str) and "%" in disc_raw:
        return [gross_line * (Decimal("1") - d_val / Decimal("100"))]
    if Decimal("0") <= d_val < Decimal("1"):
        return [gross_line * (Decimal("1") - d_val)]
    candidates = [gross_line - d_val]
    if Decimal("0") <= d_val <= Decimal("100"):
        candidates.append(gross_line * (Decimal("1") - d_val / Decimal("100")))
    return candidates


def _expected_line_totals(item: dict[str, Any], gross_line: Decimal) -> list[Decimal]:
    disc_pct_key, disc_pct_raw = first_field_with_key(
        item, ("discount_rate", "discount_pct", "discount_percent")
    )
    if disc_pct_key is not None:
        rate = _parse_rate_fraction(disc_pct_raw)
        return [gross_line * (Decimal("1") - rate)] if rate is not None else []

    disc_amt = to_decimal(first_field(item, ("discount_amount", "discount_value")))
    if disc_amt is not None:
        return [gross_line - disc_amt]

    disc_key, disc_raw = first_field_with_key(item, ("discount",))
    if disc_key is not None and disc_raw is not None:
        return _generic_discount_candidates(gross_line, disc_raw)

    return [gross_line]


def _check_single_line_item(
    doc_name: str,
    idx: int,
    item: dict[str, Any],
    *,
    locale: str | None = None,
) -> tuple[Decimal | None, FraudFinding | None]:
    line_total = to_decimal(
        first_field(item, ("total", "amount", "line_total", "net_total")), locale=locale
    )
    qty = to_decimal(first_field(item, ("quantity", "qty", "units")), locale=locale)
    unit_price = to_decimal(
        first_field(item, ("unit_price", "price", "rate", "unit_cost")), locale=locale
    )
    if qty is None or unit_price is None or line_total is None:
        return line_total, None

    expected_candidates = _expected_line_totals(item, qty * unit_price)
    if not expected_candidates:
        return line_total, None

    best_expected = min(expected_candidates, key=lambda exp, target=line_total: abs(exp - target))
    diff = abs(best_expected - line_total)
    if diff <= Decimal("0.02"):
        return line_total, None

    finding = FraudFinding(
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
    return line_total, finding


def _check_line_item_formulas(
    doc_name: str,
    raw_items: list[Any],
    *,
    locale: str | None = None,
) -> tuple[list[FraudFinding], list[Decimal]]:
    findings: list[FraudFinding] = []
    item_amounts: list[Decimal] = []

    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            continue
        line_total, finding = _check_single_line_item(doc_name, idx, item, locale=locale)
        if line_total is not None:
            item_amounts.append(line_total)
        if finding is not None:
            findings.append(finding)

    return findings, item_amounts


@dataclass(frozen=True, slots=True)
class _VatBucketSummary:
    bucket_mismatches: list[dict[str, Any]]
    base_sum: Decimal
    tax_sum: Decimal
    bases_counted: int
    taxes_counted: int


def _check_single_vat_bucket(
    idx: int, base: Decimal | None, rate: Decimal | None, b_tax: Decimal | None
) -> dict[str, Any] | None:
    if base is None or rate is None or b_tax is None:
        return None
    expected_tax = base * rate
    if abs(expected_tax - b_tax) <= Decimal("0.02"):
        return None
    return {
        "bucket_index": idx,
        "base": str(base),
        "rate": str(rate),
        "expected_tax": str(expected_tax.quantize(Decimal("0.01"))),
        "stated_tax": str(b_tax),
    }


def _summarize_vat_buckets(raw_buckets: list[Any]) -> _VatBucketSummary:
    bucket_mismatches: list[dict[str, Any]] = []
    base_sum = Decimal("0")
    tax_sum = Decimal("0")
    bases_counted = 0
    taxes_counted = 0

    for idx, bucket in enumerate(raw_buckets):
        if not isinstance(bucket, dict):
            continue
        base = to_decimal(first_field(bucket, ("base", "net", "taxable_amount", "subtotal")))
        rate = _parse_rate_fraction(first_field(bucket, ("rate", "vat_rate", "tax_rate")))
        b_tax = to_decimal(first_field(bucket, ("tax", "vat", "tax_amount", "vat_amount")))
        if base is not None:
            base_sum += base
            bases_counted += 1
        if b_tax is not None:
            tax_sum += b_tax
            taxes_counted += 1
        mismatch = _check_single_vat_bucket(idx, base, rate, b_tax)
        if mismatch is not None:
            bucket_mismatches.append(mismatch)

    return _VatBucketSummary(
        bucket_mismatches=bucket_mismatches,
        base_sum=base_sum,
        tax_sum=tax_sum,
        bases_counted=bases_counted,
        taxes_counted=taxes_counted,
    )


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

    summary = _summarize_vat_buckets(raw_buckets)
    findings: list[FraudFinding] = []

    if summary.bucket_mismatches:
        findings.append(
            FraudFinding(
                detector="financial_math",
                tier=2,
                code="MATH_VAT_BUCKET_MISMATCH",
                severity="high",
                title="Multi-rate VAT bucket calculation mismatch",
                detail=(
                    f"[{doc_name}.vat_breakdown] {len(summary.bucket_mismatches)} VAT bucket(s) "
                    f"violate base * rate == tax_amount."
                ),
                signal_class="corroborating",
                signal_family="financial_math",
                confidence=0.88,
                field_path=f"{doc_name}.vat_breakdown",
                evidence_data={
                    "kind": "vat_bucket_diff",
                    "bucket_mismatches": summary.bucket_mismatches,
                },
            )
        )

    if (
        subtotal is not None
        and summary.bases_counted == len(raw_buckets)
        and abs(summary.base_sum - subtotal) > Decimal("0.05")
    ):
        findings.append(
            FraudFinding(
                detector="financial_math",
                tier=2,
                code="MATH_VAT_BUCKET_MISMATCH",
                severity="high",
                title="VAT bucket taxable bases do not sum to invoice subtotal",
                detail=f"[{doc_name}.vat_breakdown] sum(bases)={summary.base_sum} != subtotal({subtotal}).",
                signal_class="corroborating",
                signal_family="financial_math",
                confidence=0.88,
                field_path=f"{doc_name}.vat_breakdown",
                evidence_data={
                    "kind": "vat_bucket_sum_diff",
                    "component": "base",
                    "bucket_sum": str(summary.base_sum),
                    "stated": str(subtotal),
                },
            )
        )

    if (
        tax is not None
        and summary.taxes_counted == len(raw_buckets)
        and abs(summary.tax_sum - tax) > Decimal("0.05")
    ):
        findings.append(
            FraudFinding(
                detector="financial_math",
                tier=2,
                code="MATH_VAT_BUCKET_MISMATCH",
                severity="high",
                title="VAT bucket tax amounts do not sum to invoice total tax",
                detail=f"[{doc_name}.vat_breakdown] sum(taxes)={summary.tax_sum} != tax({tax}).",
                signal_class="corroborating",
                signal_family="financial_math",
                confidence=0.88,
                field_path=f"{doc_name}.vat_breakdown",
                evidence_data={
                    "kind": "vat_bucket_sum_diff",
                    "component": "tax",
                    "bucket_sum": str(summary.tax_sum),
                    "stated": str(tax),
                },
            )
        )

    return findings


def _check_declared_vat_rate(
    doc_name: str,
    fields: dict[str, Any],
    explicit_pct: Decimal,
    *,
    country_fallback: str | None = None,
) -> list[FraudFinding]:
    if explicit_pct < Decimal("0") or explicit_pct > Decimal("32"):
        return [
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
        ]

    country = (
        str(first_field(fields, ("country", "country_code", "issuer_country")) or "")
        .strip()
        .upper()
    ) or (country_fallback or "")
    if country not in _STATUTORY_VAT_RATES or explicit_pct in _STATUTORY_VAT_RATES[country]:
        return []

    return [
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
    ]


def _check_effective_vat_rate(
    doc_name: str, subtotal: Decimal | None, tax: Decimal | None
) -> list[FraudFinding]:
    if subtotal is None or tax is None or subtotal == 0:
        return []
    same_sign = (subtotal > 0 and tax >= 0) or (subtotal < 0 and tax <= 0)
    if not same_sign:
        return []
    effective_pct = (abs(tax) / abs(subtotal)) * Decimal("100")
    if effective_pct <= Decimal("32"):
        return []
    return [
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
    ]


def _check_statutory_vat_sanity(
    doc_name: str,
    fields: dict[str, Any],
    subtotal: Decimal | None,
    tax: Decimal | None,
    *,
    locale: str | None = None,
) -> list[FraudFinding]:
    explicit_rate_raw = first_field(fields, ("vat_rate", "tax_rate", "tva_rate"))
    explicit_pct = _parse_rate_percent(explicit_rate_raw)
    if explicit_pct is not None:
        return _check_declared_vat_rate(
            doc_name,
            fields,
            explicit_pct,
            country_fallback=locale_to_country_code(locale),
        )
    return _check_effective_vat_rate(doc_name, subtotal, tax)


def _has_conflicting_signs(a: Decimal, b: Decimal) -> bool:
    return (a < 0 < b) or (b < 0 < a)


def _credit_note_items_conflict(total: Decimal | None, item_amounts: list[Decimal]) -> bool:
    if total is None or not item_amounts:
        return False
    all_neg = all(a < 0 for a in item_amounts)
    all_pos = all(a > 0 for a in item_amounts)
    return (all_neg and total > 0) or (all_pos and total < 0)


def _find_sign_incoherence_reason(
    is_cn: bool,
    subtotal: Decimal | None,
    tax: Decimal | None,
    total: Decimal | None,
    item_amounts: list[Decimal],
) -> str | None:
    if subtotal is not None and total is not None and _has_conflicting_signs(subtotal, total):
        return f"subtotal ({subtotal}) and total ({total}) have conflicting signs"
    if (
        subtotal is not None
        and tax is not None
        and abs(tax) > Decimal("0.01")
        and _has_conflicting_signs(subtotal, tax)
    ):
        return f"subtotal ({subtotal}) and tax ({tax}) have conflicting signs"
    if is_cn and _credit_note_items_conflict(total, item_amounts):
        return f"credit note line_items sign disagrees with total ({total})"
    return None


def _check_credit_note_signs(
    doc_name: str,
    fields: dict[str, Any],
    subtotal: Decimal | None,
    tax: Decimal | None,
    total: Decimal | None,
    item_amounts: list[Decimal],
) -> list[FraudFinding]:
    is_cn = _is_credit_note(doc_name, fields)
    incoherent_reason = _find_sign_incoherence_reason(is_cn, subtotal, tax, total, item_amounts)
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


def _check_invoice_total_arithmetic(
    doc_name: str,
    subtotal: Decimal | None,
    tax: Decimal | None,
    discount: Decimal | None,
    shipping: Decimal | None,
    total: Decimal | None,
) -> list[FraudFinding]:
    if subtotal is None or total is None:
        return []
    if tax is None and discount is None:
        return []

    effective_tax = tax if tax is not None else Decimal("0")
    effective_disc = discount if discount is not None else Decimal("0")
    effective_ship = shipping if shipping is not None else Decimal("0")
    expected_total = subtotal + effective_tax - effective_disc + effective_ship
    if abs(expected_total - total) <= Decimal("0.02"):
        return []

    return [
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
    ]


def _check_invoice_line_items(
    doc_name: str,
    raw_items: Any,
    subtotal: Decimal | None,
    total: Decimal | None,
    *,
    locale: str | None = None,
) -> tuple[list[FraudFinding], list[Decimal]]:
    if not isinstance(raw_items, list) or not raw_items:
        return [], []

    findings, item_amounts = _check_line_item_formulas(doc_name, raw_items, locale=locale)
    target = subtotal if subtotal is not None else total
    if target is None or len(item_amounts) != len(raw_items):
        return findings, item_amounts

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
    return findings, item_amounts


def analyze_invoice(
    doc_name: str,
    fields: dict[str, Any],
    *,
    locale: str | None = None,
) -> list[FraudFinding]:
    """Verify invoice line-item arithmetic, totals, multi-rate VAT buckets, and sign coherence."""
    subtotal = to_decimal(
        first_field(fields, ("subtotal", "amount_ht", "net_amount")), locale=locale
    )
    tax = to_decimal(
        first_field(fields, ("tax", "tva", "vat", "tax_amount", "vat_amount")), locale=locale
    )
    discount = to_decimal(
        first_field(fields, ("discount", "discount_amount", "invoice_discount")), locale=locale
    )
    shipping = to_decimal(
        first_field(fields, ("shipping", "shipping_amount", "delivery_fee")), locale=locale
    )
    total = to_decimal(
        first_field(fields, ("total", "total_amount", "amount_ttc", "gross_amount")), locale=locale
    )

    findings = _check_invoice_total_arithmetic(doc_name, subtotal, tax, discount, shipping, total)
    raw_items = first_field(fields, ("line_items", "items", "lines"))
    item_findings, item_amounts = _check_invoice_line_items(
        doc_name, raw_items, subtotal, total, locale=locale
    )
    findings.extend(item_findings)
    findings.extend(_check_vat_buckets(doc_name, fields, subtotal, tax))
    findings.extend(_check_statutory_vat_sanity(doc_name, fields, subtotal, tax, locale=locale))
    findings.extend(_check_credit_note_signs(doc_name, fields, subtotal, tax, total, item_amounts))
    return findings


def _extract_deduction_entry(entry: Any, *, locale: str | None = None) -> Decimal | None:
    if isinstance(entry, dict):
        return to_decimal(
            first_field(entry, ("amount", "value", "total", "employee_amount")), locale=locale
        )
    return to_decimal(entry, locale=locale)


def _sum_deduction_list(entries: list[Any], *, locale: str | None = None) -> Decimal | None:
    vals = [
        amt
        for entry in entries
        if (amt := _extract_deduction_entry(entry, locale=locale)) is not None
    ]
    if not vals:
        return None
    if all(v <= 0 for v in vals):
        return sum((abs(v) for v in vals), Decimal("0"))
    return sum(vals, Decimal("0"))


def _sum_deduction_dict(mapping: dict[Any, Any], *, locale: str | None = None) -> Decimal | None:
    vals: list[Decimal] = []
    for x in mapping.values():
        val = to_decimal(x, locale=locale)
        if val is not None:
            vals.append(abs(val))
    if not vals:
        return None
    return sum(vals, Decimal("0"))


def _sum_deductions(raw_deductions: Any, *, locale: str | None = None) -> Decimal | None:
    """Sum deductions supplied as a list of dicts/numbers, a dict of amounts, or a scalar."""
    if raw_deductions is None:
        return None
    if isinstance(raw_deductions, int | float | Decimal | str):
        val = to_decimal(raw_deductions, locale=locale)
        return abs(val) if val is not None else None
    if isinstance(raw_deductions, dict):
        return _sum_deduction_dict(raw_deductions, locale=locale)
    if isinstance(raw_deductions, list):
        return _sum_deduction_list(raw_deductions, locale=locale)
    return None


def _resolve_effective_deductions(
    itemized_ded: Decimal | None, total_deductions: Decimal | None
) -> Decimal | None:
    if itemized_ded is not None:
        return itemized_ded
    if total_deductions is not None:
        return abs(total_deductions)
    return None


def _check_payslip_earnings(
    doc_name: str,
    fields: dict[str, Any],
    base_salary: Decimal | None,
    gross_pay: Decimal | None,
    overtime: Decimal | None,
    bonuses: Decimal | None,
    allowances: Decimal | None,
) -> list[FraudFinding]:
    if base_salary is None or gross_pay is None:
        return []

    has_components = any(x is not None for x in (overtime, bonuses, allowances))
    expected_gross = (
        base_salary
        + (overtime or Decimal("0"))
        + (bonuses or Decimal("0"))
        + (allowances or Decimal("0"))
    )
    if has_components and abs(expected_gross - gross_pay) > Decimal("0.02"):
        return [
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
        ]

    if (
        not has_components
        and base_salary > gross_pay + Decimal("0.02")
        and first_field(fields, ("unpaid_leave", "absences", "unpaid_absence")) is None
    ):
        return [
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
        ]
    return []


def _check_payslip_deductions_sum(
    doc_name: str,
    itemized_ded: Decimal | None,
    total_deductions: Decimal | None,
) -> list[FraudFinding]:
    if (
        itemized_ded is None
        or total_deductions is None
        or abs(itemized_ded - abs(total_deductions)) <= Decimal("0.02")
    ):
        return []
    return [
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
    ]


def _check_payslip_deduction_ratio(
    doc_name: str,
    fields: dict[str, Any],
    gross_pay: Decimal,
    net_pay: Decimal,
) -> list[FraudFinding]:
    if gross_pay < Decimal("1000") or net_pay < Decimal("0") or fields.get("tax_exempt"):
        return []
    deduction_ratio = (gross_pay - net_pay) / gross_pay
    if Decimal("0.01") <= deduction_ratio <= Decimal("0.65"):
        return []
    return [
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
    ]


def _check_payslip_net_vs_gross(
    doc_name: str,
    fields: dict[str, Any],
    gross_pay: Decimal | None,
    net_pay: Decimal | None,
    effective_ded: Decimal | None,
) -> list[FraudFinding]:
    if gross_pay is None or net_pay is None:
        return []

    findings: list[FraudFinding] = []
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
        return findings

    findings.extend(_check_payslip_deduction_ratio(doc_name, fields, gross_pay, net_pay))
    return findings


def _check_payslip_ytd(
    doc_name: str,
    gross_pay: Decimal | None,
    net_pay: Decimal | None,
    ytd_gross: Decimal | None,
    ytd_net: Decimal | None,
) -> list[FraudFinding]:
    findings: list[FraudFinding] = []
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


def analyze_payslip(
    doc_name: str, fields: dict[str, Any], *, locale: str | None = None
) -> list[FraudFinding]:
    """Verify payslip gross/net/deductions math, earnings sum, YTD monotonicity, and ratio bounds."""
    gross_pay = to_decimal(
        first_field(fields, ("gross_pay", "gross_salary", "salaire_brut")), locale=locale
    )
    net_pay = to_decimal(
        first_field(fields, ("net_pay", "net_salary", "net_a_payer", "salaire_net")),
        locale=locale,
    )
    base_salary = to_decimal(
        first_field(fields, ("base_salary", "basic_pay", "base_pay", "salaire_de_base")),
        locale=locale,
    )
    overtime = to_decimal(
        first_field(fields, ("overtime", "overtime_pay", "heures_supplementaires")),
        locale=locale,
    )
    bonuses = to_decimal(first_field(fields, ("bonuses", "bonus", "primes")), locale=locale)
    allowances = to_decimal(
        first_field(fields, ("allowances", "commissions", "other_earnings")), locale=locale
    )
    raw_deductions = first_field(fields, ("deductions", "withholdings", "cotisations"))
    total_deductions = to_decimal(
        first_field(fields, ("total_deductions", "deductions_total")), locale=locale
    )
    ytd_gross = to_decimal(
        first_field(fields, ("ytd_gross", "cumul_brut", "gross_ytd")), locale=locale
    )
    ytd_net = to_decimal(first_field(fields, ("ytd_net", "cumul_net", "net_ytd")), locale=locale)

    if all(x is None for x in (gross_pay, net_pay, base_salary, ytd_gross, ytd_net)):
        return []

    itemized_ded = _sum_deductions(raw_deductions, locale=locale)
    effective_ded = _resolve_effective_deductions(itemized_ded, total_deductions)

    findings: list[FraudFinding] = []
    findings.extend(
        _check_payslip_earnings(
            doc_name, fields, base_salary, gross_pay, overtime, bonuses, allowances
        )
    )
    findings.extend(_check_payslip_deductions_sum(doc_name, itemized_ded, total_deductions))
    findings.extend(
        _check_payslip_net_vs_gross(doc_name, fields, gross_pay, net_pay, effective_ded)
    )
    findings.extend(_check_payslip_ytd(doc_name, gross_pay, net_pay, ytd_gross, ytd_net))
    return findings


def _check_impossible_date_fields(doc_name: str, fields: dict[str, Any]) -> list[FraudFinding]:
    findings: list[FraudFinding] = []
    for key, val in fields.items():
        k_lower = key.lower()
        if not any(tok in k_lower for tok in _DATE_FIELD_TOKENS):
            continue
        impossible_msg = detect_impossible_date(val)
        if impossible_msg is None:
            continue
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
    return findings


def _extract_and_check_issue_dates(
    doc_name: str,
    fields: dict[str, Any],
    today: date,
    future_cutoff: date,
    *,
    locale: str | None = None,
) -> tuple[str | None, date | None, list[FraudFinding]]:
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
    findings: list[FraudFinding] = []

    for cand in issue_candidates:
        if cand not in lowered_fields:
            continue
        orig_key, raw_val = lowered_fields[cand]
        parsed_cand = parse_date(raw_val, locale=locale)
        if parsed_cand is None:
            continue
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
    return issue_key, issue_dt, findings


def _check_id_date_chronology(
    doc_name: str,
    birth_dt: date | None,
    expiry_dt: date | None,
    issue_key: str | None,
    issue_dt: date | None,
) -> list[FraudFinding]:
    findings: list[FraudFinding] = []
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
    return findings


def _check_due_date_chronology(
    doc_name: str,
    fields: dict[str, Any],
    issue_dt: date | None,
    *,
    locale: str | None = None,
) -> list[FraudFinding]:
    due_dt = parse_date(first_field(fields, ("due_date", "payment_due_date")), locale=locale)
    if issue_dt is None or due_dt is None or due_dt >= issue_dt:
        return []
    return [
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
    ]


def _check_period_chronology(
    doc_name: str,
    fields: dict[str, Any],
    *,
    locale: str | None = None,
) -> list[FraudFinding]:
    period_start = parse_date(
        first_field(fields, ("pay_period_start", "period_start")), locale=locale
    )
    period_end = parse_date(first_field(fields, ("pay_period_end", "period_end")), locale=locale)
    if period_start is None or period_end is None or period_end >= period_start:
        return []
    return [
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
    ]


def analyze_dates(
    doc_name: str,
    fields: dict[str, Any],
    *,
    reference_date: date | None = None,
    locale: str | None = None,
) -> list[FraudFinding]:
    """Check impossible calendar dates, future issue dates, and date chronology errors."""
    today = reference_date or datetime.now(UTC).date()
    future_cutoff = today + timedelta(days=2)

    findings = _check_impossible_date_fields(doc_name, fields)
    issue_key, issue_dt, issue_findings = _extract_and_check_issue_dates(
        doc_name, fields, today, future_cutoff, locale=locale
    )
    findings.extend(issue_findings)
    findings.extend(_check_due_date_chronology(doc_name, fields, issue_dt, locale=locale))

    birth_dt = parse_date(
        first_field(fields, ("birth_date", "date_of_birth", "dob")), locale=locale
    )
    expiry_dt = parse_date(first_field(fields, ("expiry_date", "expiration_date")), locale=locale)
    findings.extend(_check_id_date_chronology(doc_name, birth_dt, expiry_dt, issue_key, issue_dt))
    findings.extend(_check_period_chronology(doc_name, fields, locale=locale))
    return findings


def analyze_financial(
    doc_name: str,
    fields: dict[str, Any],
    *,
    document_type: str = "generic",
    policy: FraudPolicy | None = None,
    reference_date: date | None = None,
    locale: str | None = None,
) -> list[FraudFinding]:
    """Run Tier-2 invoice, payslip, and calendar/date sanity checks on extracted fields."""
    _ = policy
    findings: list[FraudFinding] = []
    if document_type != "payslip":
        findings.extend(analyze_invoice(doc_name, fields, locale=locale))
    if document_type in ("payslip", "generic") or any(
        k.lower() in ("gross_pay", "net_pay", "salaire_brut", "salaire_net", "ytd_gross")
        for k in fields
    ):
        findings.extend(analyze_payslip(doc_name, fields, locale=locale))
    findings.extend(analyze_dates(doc_name, fields, reference_date=reference_date, locale=locale))
    return findings
