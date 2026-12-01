"""Tier-2 bank statement ledger reconciliation, value-date holidays, and gated Benford's Law."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import holidays as holidays_lib
from scipy.stats import chisquare

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.semantic.financial import (
    detect_impossible_date,
    first_field,
    parse_date,
    to_decimal,
)
from repody_fraud.schemas.policy import FraudPolicy, get_default_policy, locale_to_country_code

_BALANCE_TOLERANCE = Decimal("0.01")
_BENFORD_MAD_THRESHOLD = 0.015
_BENFORD_MIN_ORDERS_OF_MAGNITUDE = 2.0
_BENFORD_EXPECTED: dict[int, float] = {d: math.log10(1.0 + 1.0 / d) for d in range(1, 10)}

_WIRE_SEPA_TYPES = frozenset(
    {
        "wire",
        "wire_transfer",
        "sepa",
        "sepa_transfer",
        "sepa_credit_transfer",
        "sct",
        "sepa_direct_debit",
        "sdd",
        "swift",
        "ach",
        "chaps",
        "fedwire",
        "bacs",
        "target2",
        "virement",
        "virement_sepa",
    }
)

_CARD_OR_INSTANT_EXCLUSIONS = (
    "card",
    "pos",
    "cb ",
    "carte",
    "visa",
    "mastercard",
    "amex",
    "atm",
    "cash",
    "dab",
    "instant",
    "sct_inst",
    "sct inst",
    "sepa_instant",
    "faster_payment",
    "interest",
    "fee",
    "commission",
    "apple pay",
    "google pay",
)

_WIRE_DESC_KEYWORDS = (
    "virement sepa",
    "sepa transfer",
    "sepa credit",
    "wire transfer",
    "swift transfer",
    "ach transfer",
    "fedwire",
    "target2",
)


def _extract_tx_delta(tx: dict[str, Any]) -> tuple[Decimal, Decimal, Decimal | None]:
    """Return ``(credit, debit, net_delta)`` for a transaction row."""
    credit = to_decimal(first_field(tx, ("credit", "credit_amount", "deposit", "inflow", "cr")))
    debit = to_decimal(first_field(tx, ("debit", "debit_amount", "withdrawal", "outflow", "dr")))

    if credit is not None or debit is not None:
        c_val = abs(credit) if credit is not None else Decimal("0")
        d_val = abs(debit) if debit is not None else Decimal("0")
        return c_val, d_val, c_val - d_val

    amount = to_decimal(first_field(tx, ("amount", "value", "montant")))
    if amount is None:
        return Decimal("0"), Decimal("0"), None

    direction = (
        str(first_field(tx, ("direction", "dc", "credit_debit", "side")) or "").strip().lower()
    )
    if direction in ("debit", "dr", "out", "withdrawal", "d"):
        return Decimal("0"), abs(amount), -abs(amount)
    if direction in ("credit", "cr", "in", "deposit", "c"):
        return abs(amount), Decimal("0"), abs(amount)

    if amount >= 0:
        return amount, Decimal("0"), amount
    return Decimal("0"), abs(amount), amount


def _row_balance(row: dict[str, Any]) -> Decimal | None:
    return to_decimal(first_field(row, ("balance", "running_balance", "solde")))


def _balances_match(base: Decimal | None, delta: Decimal | None, target: Decimal | None) -> bool:
    if base is None or delta is None or target is None:
        return False
    return abs((base + delta) - target) <= _BALANCE_TOLERANCE


def _dates_strictly_descending(rows: list[dict[str, Any]], *, locale: str | None = None) -> bool:
    dates = [
        parse_date(first_field(r, ("date", "booking_date", "transaction_date")), locale=locale)
        for r in rows
    ]
    present_dates = [d for d in dates if d is not None]
    if len(present_dates) < 2 or present_dates[0] == present_dates[-1]:
        return False
    return all(present_dates[i] >= present_dates[i + 1] for i in range(len(present_dates) - 1))


def _is_descending_statement(
    rows: list[dict[str, Any]],
    opening_balance: Decimal | None,
    closing_balance: Decimal | None,
    *,
    locale: str | None = None,
) -> bool:
    """Detect legitimate newest-first (reverse-chronological) bank statements."""
    if not _dates_strictly_descending(rows, locale=locale):
        return False

    first_bal = _row_balance(rows[0])
    last_bal = _row_balance(rows[-1])
    _, _, delta0 = _extract_tx_delta(rows[0])

    # If opening_balance explicitly matches forward row 0, treat as forward-ordered (dates are out of order).
    if _balances_match(opening_balance, delta0, first_bal):
        return False

    if _balances_match(closing_balance, Decimal("0"), first_bal):
        return True

    _, _, delta_last = _extract_tx_delta(rows[-1])
    if _balances_match(opening_balance, delta_last, last_bal):
        return True

    # Verify whether reversed rows satisfy running balance while forward rows do not.
    if first_bal is None or last_bal is None or len(rows) < 2:
        return False
    second_bal = _row_balance(rows[1])
    return _balances_match(second_bal, delta0, first_bal)


def _infer_country_code(
    fields: dict[str, Any], *, country_fallback: str | None = None
) -> str | None:
    explicit = first_field(fields, ("country", "country_code", "bank_country", "jurisdiction"))
    if isinstance(explicit, str) and len(explicit.strip()) == 2 and explicit.strip().isalpha():
        return explicit.strip().upper()
    iban = first_field(fields, ("iban", "account_iban", "bank_iban"))
    if isinstance(iban, str):
        cleaned = iban.strip().replace(" ", "").upper()
        if len(cleaned) >= 15 and cleaned[:2].isalpha():
            return cleaned[:2]
    return country_fallback


def _classify_wire_sepa(tx: dict[str, Any]) -> tuple[bool, bool]:
    """Return ``(is_wire_sepa, is_explicit_type)`` while strictly excluding card/instant traffic."""
    tx_type = (
        str(first_field(tx, ("type", "payment_type", "channel", "category")) or "").strip().lower()
    )
    desc = (
        str(first_field(tx, ("description", "label", "memo", "narrative", "reference")) or "")
        .strip()
        .lower()
    )
    combined = f"{tx_type} {desc}"

    if any(excl in combined for excl in _CARD_OR_INSTANT_EXCLUSIONS):
        return False, False
    if tx_type in _WIRE_SEPA_TYPES:
        return True, True
    if any(kw in desc for kw in _WIRE_DESC_KEYWORDS):
        return True, False
    return False, False


def _leading_nonzero_digit(amount: Decimal) -> int | None:
    """Extract the first significant non-zero decimal digit (1..9) of ``abs(amount)``."""
    val = abs(amount)
    if val <= 0 or not val.is_finite():
        return None
    for ch in format(val, "f"):
        if "1" <= ch <= "9":
            return int(ch)
    return None


def compute_benford_mad(amounts: list[Decimal]) -> dict[str, Any] | None:
    """Compute Nigrini first-digit MAD and Chi-square statistics for positive transaction amounts."""
    positive = [abs(a) for a in amounts if a is not None and a != 0 and a.is_finite()]
    if not positive:
        return None

    min_amt = float(min(positive))
    max_amt = float(max(positive))
    if min_amt <= 0.0 or max_amt <= 0.0:
        return None
    orders_of_magnitude = math.log10(max_amt) - math.log10(min_amt)

    counts = dict.fromkeys(range(1, 10), 0)
    total = 0
    for amt in positive:
        digit = _leading_nonzero_digit(amt)
        if digit is not None:
            counts[digit] += 1
            total += 1
    if total == 0:
        return None

    observed_props = {d: counts[d] / total for d in range(1, 10)}
    mad = sum(abs(observed_props[d] - _BENFORD_EXPECTED[d]) for d in range(1, 10)) / 9.0

    obs_vec = [counts[d] for d in range(1, 10)]
    exp_vec = [_BENFORD_EXPECTED[d] * total for d in range(1, 10)]
    chi2_res = chisquare(obs_vec, f_exp=exp_vec)

    return {
        "n": total,
        "orders_of_magnitude": round(orders_of_magnitude, 3),
        "mad": round(mad, 6),
        "chi2_stat": round(float(chi2_res.statistic), 4),
        "p_value": round(float(chi2_res.pvalue), 6),
        "observed": {str(d): round(observed_props[d], 4) for d in range(1, 10)},
        "expected": {str(d): round(_BENFORD_EXPECTED[d], 4) for d in range(1, 10)},
    }


def _collect_wire_date_candidates(
    rows: list[dict[str, Any]],
    *,
    locale: str | None = None,
) -> tuple[list[tuple[int, date, str, bool, bool]], set[int]]:
    dated_candidates: list[tuple[int, date, str, bool, bool]] = []
    years: set[int] = set()

    for idx, tx in enumerate(rows):
        is_wire, is_explicit_type = _classify_wire_sepa(tx)
        if not is_wire:
            continue
        raw_value_date = first_field(tx, ("value_date", "settlement_date", "date_valeur"))
        has_explicit_value_date = raw_value_date is not None
        target_dt = parse_date(raw_value_date, locale=locale) or parse_date(
            first_field(tx, ("date", "booking_date", "transaction_date")), locale=locale
        )
        if target_dt is None:
            continue
        desc = str(first_field(tx, ("description", "label", "memo")) or "")
        dated_candidates.append((idx, target_dt, desc, is_explicit_type, has_explicit_value_date))
        years.add(target_dt.year)

    return dated_candidates, years


def _find_holiday_violations(
    dated_candidates: list[tuple[int, date, str, bool, bool]],
    cal: Any,
) -> tuple[list[dict[str, Any]], bool]:
    violations: list[dict[str, Any]] = []
    any_hard_holiday = False
    for idx, dt, desc, is_explicit_type, has_explicit_value_date in dated_candidates:
        holiday_name = cal.get(dt)
        is_weekend = dt.weekday() >= 5
        if holiday_name is None and not is_weekend:
            continue
        if holiday_name is not None and is_explicit_type and has_explicit_value_date:
            any_hard_holiday = True
        violations.append(
            {
                "row_index": idx,
                "date": dt.isoformat(),
                "reason": str(holiday_name) if holiday_name else dt.strftime("%A"),
                "is_public_holiday": holiday_name is not None,
                "description": desc,
            }
        )
    return violations, any_hard_holiday


def _check_holiday_value_dates(
    doc_name: str,
    rows: list[dict[str, Any]],
    country_code: str,
    *,
    locale: str | None = None,
) -> list[FraudFinding]:
    dated_candidates, years = _collect_wire_date_candidates(rows, locale=locale)
    if not dated_candidates:
        return []

    try:
        cal = holidays_lib.country_holidays(country_code, years=sorted(years))
    except NotImplementedError:
        return []

    violations, any_hard_holiday = _find_holiday_violations(dated_candidates, cal)
    if not violations:
        return []

    return [
        FraudFinding(
            detector="bank_statement",
            tier=2,
            code="BANK_HOLIDAY_VALUE_DATE",
            severity="medium" if any_hard_holiday else "low",
            title="Wire/SEPA settlement value date falls on non-banking day",
            detail=(
                f"[{doc_name}] {len(violations)} wire/SEPA transaction(s) settle on "
                f"{country_code} bank holiday or weekend ({violations[0]['date']}: "
                f"{violations[0]['reason']})."
            ),
            signal_class="corroborating" if any_hard_holiday else "contextual",
            signal_family="bank_ledger",
            confidence=0.72 if any_hard_holiday else 0.55,
            field_path=f"{doc_name}.transactions",
            evidence_data={
                "kind": "bank_holiday_value_date",
                "country": country_code,
                "violations": violations,
            },
        )
    ]


@dataclass(frozen=True, slots=True)
class _LedgerScanResult:
    findings: list[FraudFinding]
    total_credits: Decimal
    total_debits: Decimal
    tx_amounts_for_benford: list[Decimal]
    last_row_balance: Decimal | None


def _check_statement_period(
    doc_name: str, start_dt: date | None, end_dt: date | None
) -> list[FraudFinding]:
    if start_dt is None or end_dt is None or end_dt >= start_dt:
        return []
    return [
        FraudFinding(
            detector="bank_statement",
            tier=2,
            code="BANK_STATEMENT_PERIOD_INVALID",
            severity="high",
            title="Bank statement end date precedes start date",
            detail=f"[{doc_name}] end_date ({end_dt}) < start_date ({start_dt}).",
            signal_class="corroborating",
            signal_family="bank_ledger",
            confidence=0.85,
            field_path=f"{doc_name}.statement_end_date",
            evidence_data={
                "kind": "statement_period_invalid",
                "start_date": start_dt.isoformat(),
                "end_date": end_dt.isoformat(),
            },
        )
    ]


def _check_summary_reconciliation(
    doc_name: str,
    opening_balance: Decimal | None,
    closing_balance: Decimal | None,
    stated_total_credits: Decimal | None,
    stated_total_debits: Decimal | None,
) -> list[FraudFinding]:
    if (
        opening_balance is None
        or closing_balance is None
        or stated_total_credits is None
        or stated_total_debits is None
    ):
        return []
    expected_closing = opening_balance + abs(stated_total_credits) - abs(stated_total_debits)
    if abs(expected_closing - closing_balance) <= _BALANCE_TOLERANCE:
        return []
    return [
        FraudFinding(
            detector="bank_statement",
            tier=2,
            code="BANK_STATEMENT_RECONCILIATION_MISMATCH",
            severity="critical",
            title="Bank statement summary balances fail to reconcile",
            detail=(
                f"[{doc_name}] opening({opening_balance}) + credits({abs(stated_total_credits)}) "
                f"- debits({abs(stated_total_debits)}) = {expected_closing} != "
                f"closing({closing_balance})."
            ),
            signal_class="hard",
            signal_family="bank_ledger",
            confidence=0.96,
            field_path=f"{doc_name}.closing_balance",
            evidence_data={
                "kind": "statement_reconciliation_diff",
                "opening_balance": str(opening_balance),
                "total_credits": str(abs(stated_total_credits)),
                "total_debits": str(abs(stated_total_debits)),
                "expected_closing": str(expected_closing),
                "stated_closing": str(closing_balance),
                "diff": str((closing_balance - expected_closing).quantize(Decimal("0.01"))),
            },
        )
    ]


def _check_tx_impossible_dates(
    doc_name: str, dict_rows: list[dict[str, Any]]
) -> list[FraudFinding]:
    findings: list[FraudFinding] = []
    date_keys = ("date", "booking_date", "transaction_date", "value_date")
    for idx, tx in enumerate(dict_rows):
        for date_key in date_keys:
            if date_key not in tx:
                continue
            err = detect_impossible_date(tx[date_key])
            if err is None:
                continue
            findings.append(
                FraudFinding(
                    detector="bank_statement",
                    tier=2,
                    code="IMPOSSIBLE_CALENDAR_DATE",
                    severity="critical",
                    title="Bank transaction contains a non-existent calendar date",
                    detail=f"[{doc_name}.transactions[{idx}].{date_key}] {err}",
                    signal_class="hard",
                    signal_family="bank_ledger",
                    confidence=0.95,
                    field_path=f"{doc_name}.transactions[{idx}].{date_key}",
                    evidence_data={
                        "kind": "impossible_date",
                        "row_index": idx,
                        "raw_value": str(tx[date_key]),
                    },
                )
            )
    return findings


def _build_balance_mismatch_entry(
    idx: int,
    tx: dict[str, Any],
    prev_balance: Decimal,
    delta: Decimal,
    stated_bal: Decimal,
) -> dict[str, Any] | None:
    expected = prev_balance + delta
    diff = stated_bal - expected
    if abs(diff) <= _BALANCE_TOLERANCE:
        return None
    raw_dt = first_field(tx, ("date", "booking_date", "transaction_date"))
    desc = str(first_field(tx, ("description", "label", "memo")) or "")
    return {
        "row_index": idx,
        "date": str(raw_dt) if raw_dt is not None else None,
        "description": desc,
        "prev_balance": str(prev_balance),
        "delta": str(delta),
        "expected": str(expected.quantize(Decimal("0.01"))),
        "stated": str(stated_bal),
        "diff": str(diff.quantize(Decimal("0.01"))),
    }


def _next_running_balance(
    prev_balance: Decimal | None, delta: Decimal | None, stated_bal: Decimal | None
) -> Decimal | None:
    if stated_bal is not None:
        return stated_bal
    if prev_balance is not None and delta is not None:
        return prev_balance + delta
    return prev_balance


def _record_benford_amounts(
    tx_amounts_for_benford: list[Decimal], credit: Decimal, debit: Decimal
) -> None:
    if credit > 0:
        tx_amounts_for_benford.append(credit)
    if debit > 0:
        tx_amounts_for_benford.append(debit)


def _scan_running_balances(
    doc_name: str,
    ordered_rows: list[dict[str, Any]],
    opening_balance: Decimal | None,
) -> _LedgerScanResult:
    prev_balance: Decimal | None = opening_balance
    rows_checked = 0
    mismatches: list[dict[str, Any]] = []
    total_credits = Decimal("0")
    total_debits = Decimal("0")
    tx_amounts_for_benford: list[Decimal] = []
    last_row_balance: Decimal | None = None

    for idx, tx in enumerate(ordered_rows):
        credit, debit, delta = _extract_tx_delta(tx)
        total_credits += credit
        total_debits += debit
        _record_benford_amounts(tx_amounts_for_benford, credit, debit)

        stated_bal = _row_balance(tx)
        if stated_bal is not None:
            last_row_balance = stated_bal

        if prev_balance is not None and delta is not None and stated_bal is not None:
            rows_checked += 1
            entry = _build_balance_mismatch_entry(idx, tx, prev_balance, delta, stated_bal)
            if entry is not None:
                mismatches.append(entry)
        prev_balance = _next_running_balance(prev_balance, delta, stated_bal)

    findings: list[FraudFinding] = []
    if mismatches:
        findings.append(
            FraudFinding(
                detector="bank_statement",
                tier=2,
                code="BANK_RUNNING_BALANCE_IMPOSSIBLE",
                severity="critical",
                title="Bank statement running-balance arithmetic is mathematically impossible",
                detail=(
                    f"[{doc_name}] {len(mismatches)} of {rows_checked} ledger row(s) fail "
                    f"prev_balance + credit - debit == balance (first diff: {mismatches[0]['diff']})."
                ),
                signal_class="hard",
                signal_family="bank_ledger",
                confidence=0.97,
                field_path=f"{doc_name}.transactions",
                evidence_data={
                    "kind": "running_balance_diff",
                    "rows_checked": rows_checked,
                    "mismatches": mismatches,
                },
            )
        )

    return _LedgerScanResult(
        findings=findings,
        total_credits=total_credits,
        total_debits=total_debits,
        tx_amounts_for_benford=tx_amounts_for_benford,
        last_row_balance=last_row_balance,
    )


def _check_statement_closing_reconciliation(
    doc_name: str,
    opening_balance: Decimal | None,
    closing_balance: Decimal | None,
    ledger: _LedgerScanResult,
) -> list[FraudFinding]:
    if closing_balance is None:
        return []

    if opening_balance is not None:
        expected_closing = opening_balance + ledger.total_credits - ledger.total_debits
        closing_diff = closing_balance - expected_closing
        if abs(closing_diff) > _BALANCE_TOLERANCE:
            return [
                FraudFinding(
                    detector="bank_statement",
                    tier=2,
                    code="BANK_STATEMENT_RECONCILIATION_MISMATCH",
                    severity="critical",
                    title="Bank statement opening/closing balances fail to reconcile with transactions",
                    detail=(
                        f"[{doc_name}] opening({opening_balance}) + credits({ledger.total_credits}) "
                        f"- debits({ledger.total_debits}) = {expected_closing} != closing({closing_balance})."
                    ),
                    signal_class="hard",
                    signal_family="bank_ledger",
                    confidence=0.96,
                    field_path=f"{doc_name}.closing_balance",
                    evidence_data={
                        "kind": "statement_reconciliation_diff",
                        "opening_balance": str(opening_balance),
                        "total_credits": str(ledger.total_credits),
                        "total_debits": str(ledger.total_debits),
                        "expected_closing": str(expected_closing.quantize(Decimal("0.01"))),
                        "stated_closing": str(closing_balance),
                        "diff": str(closing_diff.quantize(Decimal("0.01"))),
                    },
                )
            ]

    last_row_balance = ledger.last_row_balance
    if last_row_balance is None or abs(last_row_balance - closing_balance) <= _BALANCE_TOLERANCE:
        return []

    return [
        FraudFinding(
            detector="bank_statement",
            tier=2,
            code="BANK_STATEMENT_RECONCILIATION_MISMATCH",
            severity="critical",
            title="Final transaction balance disagrees with stated closing balance",
            detail=(
                f"[{doc_name}] final_row_balance({last_row_balance}) != "
                f"closing_balance({closing_balance})."
            ),
            signal_class="hard",
            signal_family="bank_ledger",
            confidence=0.96,
            field_path=f"{doc_name}.closing_balance",
            evidence_data={
                "kind": "statement_reconciliation_diff",
                "last_row_balance": str(last_row_balance),
                "stated_closing": str(closing_balance),
                "diff": str((closing_balance - last_row_balance).quantize(Decimal("0.01"))),
            },
        )
    ]


def _is_outside_period(tx_dt: date, start_dt: date | None, end_dt: date | None) -> bool:
    if start_dt is not None and tx_dt < start_dt:
        return True
    return end_dt is not None and tx_dt > end_dt


def _collect_tx_dates_and_period_violations(
    ordered_rows: list[dict[str, Any]],
    start_dt: date | None,
    end_dt: date | None,
    *,
    locale: str | None = None,
) -> tuple[list[tuple[int, date]], list[dict[str, Any]]]:
    tx_dates: list[tuple[int, date]] = []
    out_of_period: list[dict[str, Any]] = []
    for idx, tx in enumerate(ordered_rows):
        tx_dt = parse_date(
            first_field(tx, ("date", "booking_date", "transaction_date")), locale=locale
        )
        if tx_dt is None:
            continue
        tx_dates.append((idx, tx_dt))
        if _is_outside_period(tx_dt, start_dt, end_dt):
            out_of_period.append(
                {
                    "row_index": idx,
                    "date": tx_dt.isoformat(),
                    "start_date": start_dt.isoformat() if start_dt else None,
                    "end_date": end_dt.isoformat() if end_dt else None,
                }
            )
    return tx_dates, out_of_period


def _find_date_order_inversions(tx_dates: list[tuple[int, date]]) -> list[dict[str, Any]]:
    out_of_order: list[dict[str, Any]] = []
    for pos in range(1, len(tx_dates)):
        prev_idx, prev_dt = tx_dates[pos - 1]
        curr_idx, curr_dt = tx_dates[pos]
        if curr_dt < prev_dt:
            out_of_order.append(
                {
                    "prev_row_index": prev_idx,
                    "prev_date": prev_dt.isoformat(),
                    "row_index": curr_idx,
                    "date": curr_dt.isoformat(),
                }
            )
    return out_of_order


def _check_tx_chronology_and_period(
    doc_name: str,
    ordered_rows: list[dict[str, Any]],
    start_dt: date | None,
    end_dt: date | None,
    *,
    locale: str | None = None,
) -> list[FraudFinding]:
    findings: list[FraudFinding] = []
    tx_dates, out_of_period = _collect_tx_dates_and_period_violations(
        ordered_rows, start_dt, end_dt, locale=locale
    )
    if out_of_period:
        findings.append(
            FraudFinding(
                detector="bank_statement",
                tier=2,
                code="BANK_TRANSACTION_OUTSIDE_PERIOD",
                severity="high",
                title="Bank transactions fall outside declared statement period",
                detail=(
                    f"[{doc_name}] {len(out_of_period)} transaction(s) fall outside "
                    f"[{start_dt}, {end_dt}] (first: {out_of_period[0]['date']})."
                ),
                signal_class="corroborating",
                signal_family="bank_ledger",
                confidence=0.82,
                field_path=f"{doc_name}.transactions",
                evidence_data={
                    "kind": "period_bounds_violation",
                    "violations": out_of_period,
                },
            )
        )

    out_of_order = _find_date_order_inversions(tx_dates)
    if out_of_order:
        findings.append(
            FraudFinding(
                detector="bank_statement",
                tier=2,
                code="BANK_TRANSACTION_ORDER_ANOMALY",
                severity="medium",
                title="Bank transactions are out of chronological order",
                detail=(
                    f"[{doc_name}] {len(out_of_order)} chronological inversion(s) detected "
                    f"(e.g. {out_of_order[0]['date']} follows {out_of_order[0]['prev_date']})."
                ),
                signal_class="corroborating",
                signal_family="bank_ledger",
                confidence=0.72,
                field_path=f"{doc_name}.transactions",
                evidence_data={
                    "kind": "transaction_order_anomaly",
                    "inversions": out_of_order,
                },
            )
        )
    return findings


def _check_benford_conformity(
    doc_name: str,
    tx_amounts_for_benford: list[Decimal],
    effective_policy: FraudPolicy,
) -> list[FraudFinding]:
    if (
        not effective_policy.enable_benford_check
        or len(tx_amounts_for_benford) < effective_policy.benford_min_rows
    ):
        return []

    stats = compute_benford_mad(tx_amounts_for_benford)
    if (
        stats is None
        or stats["n"] < effective_policy.benford_min_rows
        or stats["orders_of_magnitude"] < _BENFORD_MIN_ORDERS_OF_MAGNITUDE
        or stats["mad"] <= _BENFORD_MAD_THRESHOLD
    ):
        return []

    return [
        FraudFinding(
            detector="bank_statement",
            tier=2,
            code="BENFORD_MAD_NONCONFORMITY",
            severity="medium",
            title="Transaction amounts fail Benford's Law first-digit conformity (Nigrini MAD)",
            detail=(
                f"[{doc_name}] MAD={stats['mad']:.4f} > {_BENFORD_MAD_THRESHOLD} across "
                f"N={stats['n']} amounts spanning {stats['orders_of_magnitude']:.2f} orders of magnitude."
            ),
            signal_class="corroborating",
            signal_family="statistical_benford",
            confidence=0.65,
            field_path=f"{doc_name}.transactions",
            evidence_data={
                "kind": "benford_mad",
                "threshold": _BENFORD_MAD_THRESHOLD,
                **stats,
            },
        )
    ]


def analyze_bank_statement(
    doc_name: str,
    fields: dict[str, Any],
    *,
    policy: FraudPolicy | None = None,
    locale: str | None = None,
) -> list[FraudFinding]:
    """Run Tier-2 bank statement ledger reconciliation, dates, holidays, and gated Benford checks."""
    raw_txs = first_field(fields, ("transactions", "entries", "rows", "movements", "operations"))
    opening_balance = to_decimal(
        first_field(
            fields, ("opening_balance", "previous_balance", "starting_balance", "solde_initial")
        )
    )
    closing_balance = to_decimal(
        first_field(fields, ("closing_balance", "ending_balance", "final_balance", "solde_final"))
    )
    stated_total_credits = to_decimal(first_field(fields, ("total_credits", "credits_total")))
    stated_total_debits = to_decimal(first_field(fields, ("total_debits", "debits_total")))

    has_statement_fields = any(
        x is not None
        for x in (
            raw_txs,
            opening_balance,
            closing_balance,
            stated_total_credits,
            stated_total_debits,
        )
    )
    if not has_statement_fields:
        return []

    effective_policy = policy or get_default_policy("bank_statement")
    start_dt = parse_date(
        first_field(fields, ("statement_start_date", "period_start", "start_date", "from_date")),
        locale=locale,
    )
    end_dt = parse_date(
        first_field(fields, ("statement_end_date", "period_end", "end_date", "to_date")),
        locale=locale,
    )

    findings = _check_statement_period(doc_name, start_dt, end_dt)

    # Summary-only reconciliation when no transaction rows are provided
    if not isinstance(raw_txs, list) or not raw_txs:
        findings.extend(
            _check_summary_reconciliation(
                doc_name,
                opening_balance,
                closing_balance,
                stated_total_credits,
                stated_total_debits,
            )
        )
        return findings

    dict_rows = [tx for tx in raw_txs if isinstance(tx, dict)]
    if not dict_rows:
        return findings

    findings.extend(_check_tx_impossible_dates(doc_name, dict_rows))

    descending = _is_descending_statement(
        dict_rows, opening_balance, closing_balance, locale=locale
    )
    ordered_rows = list(reversed(dict_rows)) if descending else dict_rows

    ledger = _scan_running_balances(doc_name, ordered_rows, opening_balance)
    findings.extend(ledger.findings)
    findings.extend(
        _check_statement_closing_reconciliation(doc_name, opening_balance, closing_balance, ledger)
    )
    findings.extend(
        _check_tx_chronology_and_period(doc_name, ordered_rows, start_dt, end_dt, locale=locale)
    )

    country_code = _infer_country_code(fields, country_fallback=locale_to_country_code(locale))
    if country_code is not None:
        findings.extend(
            _check_holiday_value_dates(doc_name, ordered_rows, country_code, locale=locale)
        )

    findings.extend(
        _check_benford_conformity(doc_name, ledger.tx_amounts_for_benford, effective_policy)
    )
    return findings
