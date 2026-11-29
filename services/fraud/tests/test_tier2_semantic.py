"""Comprehensive Tier-2 semantic tests: bank statements, invoices, payslips, identity, cross-doc."""

from __future__ import annotations

import math
from datetime import date
from decimal import Decimal
from typing import Any

from repody_fraud.detectors.cross_field import analyze_cross_field, analyze_cross_field_logic
from repody_fraud.detectors.semantic import (
    analyze_bank_statement,
    analyze_cross_document,
    analyze_dates,
    analyze_financial,
    analyze_identity,
    compute_benford_mad,
    compute_mrz_check_digit,
    validate_eu_vat,
    validate_fr_nir,
    validate_fr_siren,
    validate_fr_siret,
    validate_fr_tva,
    validate_lei,
    validate_mrz_lines,
    validate_us_aba,
)
from repody_fraud.schemas.policy import get_default_policy


def _assert_rich_metadata(findings: list[Any]) -> None:
    """Assert every emitted FraudFinding carries calibrated signal metadata and evidence_data."""
    for finding in findings:
        assert finding.tier == 2
        assert finding.signal_class in ("hard", "corroborating", "contextual")
        assert finding.signal_family
        assert finding.signal_family != "general"
        assert 0.0 < finding.confidence <= 1.0
        assert finding.field_path
        assert isinstance(finding.evidence_data, dict)
        assert "kind" in finding.evidence_data


# ---------------------------------------------------------------------------
# 1. Bank Statement Reconciliation, Dates, Holidays, and Gated Benford's Law
# ---------------------------------------------------------------------------


def test_bank_statement_clean_ascending_and_descending() -> None:
    txs = [
        {
            "date": "2026-01-05",
            "value_date": "2026-01-05",
            "type": "sepa_transfer",
            "description": "VIR SEPA ACME TECHNOLOGIES",
            "credit": "2500.00",
            "debit": "0.00",
            "balance": "3500.00",
        },
        {
            "date": "2026-01-10",
            "type": "card",
            "description": "CARTE VISA SUPERMARKET",
            "credit": "0.00",
            "debit": "125.50",
            "balance": "3374.50",
        },
        {
            "date": "2026-01-15",
            "value_date": "2026-01-15",
            "type": "wire",
            "description": "LOYER APPARTEMENT",
            "credit": "0.00",
            "debit": "950.00",
            "balance": "2424.50",
        },
    ]
    ascending = {
        "country": "FR",
        "statement_start_date": "2026-01-01",
        "statement_end_date": "2026-01-31",
        "opening_balance": "1000.00",
        "closing_balance": "2424.50",
        "transactions": txs,
    }
    assert analyze_bank_statement("BankStatement", ascending) == []

    descending = {**ascending, "transactions": list(reversed(txs))}
    assert analyze_bank_statement("BankStatement", descending) == []


def test_bank_statement_running_balance_impossible_is_hard_signal() -> None:
    statement = {
        "opening_balance": "1000.00",
        "closing_balance": "5000.00",
        "statement_start_date": "2026-01-01",
        "statement_end_date": "2026-01-31",
        "transactions": [
            {
                "date": "2026-01-05",
                "description": "Salary",
                "credit": "2000.00",
                "debit": "0.00",
                "balance": "3000.00",
            },
            # Forged balance inflated from 2500.00 -> 5000.00
            {
                "date": "2026-01-12",
                "description": "Rent",
                "credit": "0.00",
                "debit": "500.00",
                "balance": "5000.00",
            },
        ],
    }
    findings = analyze_bank_statement("BankStatement", statement)
    _assert_rich_metadata(findings)
    by_code = {f.code: f for f in findings}
    assert "BANK_RUNNING_BALANCE_IMPOSSIBLE" in by_code
    assert "BANK_STATEMENT_RECONCILIATION_MISMATCH" in by_code

    rb = by_code["BANK_RUNNING_BALANCE_IMPOSSIBLE"]
    assert rb.signal_class == "hard"
    assert rb.signal_family == "bank_ledger"
    assert rb.confidence == 0.97
    assert rb.evidence_data is not None
    assert rb.evidence_data["kind"] == "running_balance_diff"
    assert rb.evidence_data["rows_checked"] == 2
    assert len(rb.evidence_data["mismatches"]) == 1
    assert rb.evidence_data["mismatches"][0]["diff"] == "2500.00"


def test_bank_statement_chronology_period_and_holiday_rules() -> None:
    # 2026-01-01 is New Year's Day (French statutory bank holiday)
    statement = {
        "iban": "FR7630006000011234567890189",
        "statement_start_date": "2026-01-01",
        "statement_end_date": "2026-01-31",
        "opening_balance": "1000.00",
        "closing_balance": "1900.00",
        "transactions": [
            {
                "date": "2026-01-10",
                "value_date": "2026-01-01",
                "type": "sepa_transfer",
                "description": "VIR SEPA EMPLOYER",
                "credit": "1000.00",
                "debit": "0.00",
                "balance": "2000.00",
            },
            {
                "date": "2026-01-06",  # Chronological inversion after 2026-01-10
                "type": "card",
                "description": "CARD PURCHASE",
                "credit": "0.00",
                "debit": "50.00",
                "balance": "1950.00",
            },
            {
                "date": "2026-02-03",  # Outside statement period
                "type": "card",
                "description": "LATE CARD",
                "credit": "0.00",
                "debit": "50.00",
                "balance": "1900.00",
            },
        ],
    }
    findings = analyze_bank_statement("BankStatement", statement)
    _assert_rich_metadata(findings)
    codes = {f.code for f in findings}
    assert "BANK_HOLIDAY_VALUE_DATE" in codes
    assert "BANK_TRANSACTION_ORDER_ANOMALY" in codes
    assert "BANK_TRANSACTION_OUTSIDE_PERIOD" in codes


def test_bank_holiday_never_false_fires_on_card_settlements_or_sepa_instant() -> None:
    statement = {
        "country": "FR",
        "statement_start_date": "2026-01-01",
        "statement_end_date": "2026-01-31",
        "opening_balance": "1000.00",
        "closing_balance": "1050.00",
        "transactions": [
            {
                "date": "2026-01-01",
                "value_date": "2026-01-01",
                "type": "card",
                "description": "CB VISA BOULANGERIE",
                "credit": "0.00",
                "debit": "50.00",
                "balance": "950.00",
            },
            {
                "date": "2026-01-01",
                "value_date": "2026-01-01",
                "type": "sepa_instant",
                "description": "INSTANT TRANSFER",
                "credit": "100.00",
                "debit": "0.00",
                "balance": "1050.00",
            },
        ],
    }
    assert analyze_bank_statement("BankStatement", statement) == []


def _build_reconciled_txs(amounts: list[Decimal]) -> tuple[Decimal, list[dict[str, Any]]]:
    bal = Decimal("100000.00")
    txs: list[dict[str, Any]] = []
    for idx, amt in enumerate(amounts):
        bal += amt
        txs.append(
            {
                "date": f"2026-01-{(idx % 28) + 1:02d}",
                "credit": str(amt),
                "debit": "0.00",
                "balance": str(bal),
            }
        )
    # Sort dates non-decreasingly? Keep same date to isolate Benford gating cleanly.
    for tx in txs:
        tx["date"] = "2026-01-15"
    return bal, txs


def test_benford_law_strictly_gated_and_calibrated() -> None:
    bank_policy = get_default_policy("bank_statement")

    # 1. Small statement (50 heavily fabricated '8xxx' amounts): MUST NOT fire (< 300 rows)
    small_amts = [
        Decimal(f"{80 + (i % 10)}.00") if i % 2 == 0 else Decimal(f"{8000 + i}.00")
        for i in range(50)
    ]
    closing_small, txs_small = _build_reconciled_txs(small_amts)
    small_findings = analyze_bank_statement(
        "BankStatement",
        {
            "opening_balance": "100000.00",
            "closing_balance": str(closing_small),
            "transactions": txs_small,
        },
        policy=bank_policy,
    )
    assert all(f.code != "BENFORD_MAD_NONCONFORMITY" for f in small_findings)

    # 2. Large statement (350 rows) spanning < 2 orders of magnitude (500..900): MUST NOT fire
    narrow_amts = [Decimal(f"{500 + (i % 350)}.00") for i in range(350)]
    closing_narrow, txs_narrow = _build_reconciled_txs(narrow_amts)
    narrow_findings = analyze_bank_statement(
        "BankStatement",
        {
            "opening_balance": "100000.00",
            "closing_balance": str(closing_narrow),
            "transactions": txs_narrow,
        },
        policy=bank_policy,
    )
    assert all(f.code != "BENFORD_MAD_NONCONFORMITY" for f in narrow_findings)

    # 3. Large Benford-conforming ledger (360 rows via geometric progression spanning 3 OOM): MUST NOT fire
    conforming_amts = [Decimal(f"{10.0 * (10.0 ** (3.0 * i / 360.0)):.2f}") for i in range(360)]
    stats_ok = compute_benford_mad(conforming_amts)
    assert stats_ok is not None
    assert stats_ok["mad"] < 0.015
    closing_ok, txs_ok = _build_reconciled_txs(conforming_amts)
    ok_findings = analyze_bank_statement(
        "BankStatement",
        {
            "opening_balance": "100000.00",
            "closing_balance": str(closing_ok),
            "transactions": txs_ok,
        },
        policy=bank_policy,
    )
    assert all(f.code != "BENFORD_MAD_NONCONFORMITY" for f in ok_findings)

    # 4. Large fabricated ledger (360 rows heavily biased to leading digits 7/8/9 spanning 3 OOM): FIRES
    fabricated_amts = [
        Decimal(f"{[7, 8, 9][i % 3] * (10 ** (i % 3)) + (i % 9):.2f}") for i in range(360)
    ]
    closing_bad, txs_bad = _build_reconciled_txs(fabricated_amts)
    bad_findings = analyze_bank_statement(
        "BankStatement",
        {
            "opening_balance": "100000.00",
            "closing_balance": str(closing_bad),
            "transactions": txs_bad,
        },
        policy=bank_policy,
    )
    benford_hits = [f for f in bad_findings if f.code == "BENFORD_MAD_NONCONFORMITY"]
    assert len(benford_hits) == 1
    _assert_rich_metadata(benford_hits)
    assert benford_hits[0].signal_class == "corroborating"
    assert benford_hits[0].confidence == 0.65
    assert benford_hits[0].evidence_data is not None
    assert benford_hits[0].evidence_data["mad"] > 0.015

    # 5. Disabled policy (e.g., invoice/generic): MUST NOT fire even on fabricated data
    invoice_policy = get_default_policy("invoice")
    assert (
        analyze_bank_statement(
            "Invoice",
            {
                "opening_balance": "100000.00",
                "closing_balance": str(closing_bad),
                "transactions": txs_bad,
            },
            policy=invoice_policy,
        )
        == []
    )


# ---------------------------------------------------------------------------
# 2. Financial: Invoices, Payslips, Calendar & Dates
# ---------------------------------------------------------------------------


def test_invoice_clean_multi_vat_and_discounts_pass() -> None:
    invoice = {
        "country": "FR",
        "invoice_date": "2026-02-10",
        "due_date": "2026-03-10",
        "line_items": [
            {"quantity": 2, "unit_price": "100.00", "discount": "10%", "total": "180.00"},
            {"quantity": 4, "unit_price": "50.00", "discount_rate": 0.0, "total": "200.00"},
        ],
        "subtotal": "380.00",
        "vat_breakdown": [
            {"base": "180.00", "rate": "20%", "tax": "36.00"},
            {"base": "200.00", "rate": "10%", "tax": "20.00"},
        ],
        "tax": "56.00",
        "discount": "10.00",
        "total": "426.00",
    }
    assert (
        analyze_financial(
            "Invoice", invoice, document_type="invoice", reference_date=date(2026, 6, 1)
        )
        == []
    )


def test_invoice_tampered_line_item_vat_bucket_and_credit_note_signs() -> None:
    tampered_invoice = {
        "invoice_date": "2026-02-10",
        "due_date": "2026-02-01",
        "line_items": [
            {
                "quantity": 3,
                "unit_price": "100.00",
                "discount": "10%",
                "total": "350.00",
            },  # should be 270
        ],
        "subtotal": "300.00",
        "vat_breakdown": [
            {"base": "300.00", "rate": "20%", "tax": "90.00"},  # should be 60
        ],
        "tax": "120.00",  # 40% effective VAT rate + disagrees with bucket
        "total": "500.00",
    }
    findings = analyze_financial(
        "Invoice", tampered_invoice, document_type="invoice", reference_date=date(2026, 6, 1)
    )
    _assert_rich_metadata(findings)
    codes = {f.code for f in findings}
    assert {
        "MATH_LINE_ITEM_MISMATCH",
        "MATH_LINE_ITEMS_MISMATCH",
        "MATH_VAT_BUCKET_MISMATCH",
        "MATH_TOTAL_MISMATCH",
        "VAT_RATE_IMPLAUSIBLE",
        "DATE_CHRONOLOGY_ERROR",
    }.issubset(codes)

    bad_credit_note = {
        "is_credit_note": True,
        "subtotal": "-200.00",
        "tax": "40.00",
        "total": "240.00",
    }
    cn_findings = analyze_financial("CreditNote", bad_credit_note, document_type="invoice")
    _assert_rich_metadata(cn_findings)
    assert "CREDIT_NOTE_SIGN_INCOHERENT" in {f.code for f in cn_findings}


def test_payslip_clean_and_tampered_checks() -> None:
    clean_payslip = {
        "pay_period_start": "2026-01-01",
        "pay_period_end": "2026-01-31",
        "pay_date": "2026-01-31",
        "base_salary": "3500.00",
        "overtime": "250.00",
        "bonuses": "250.00",
        "gross_pay": "4000.00",
        "deductions": [
            {"label": "Social Security", "amount": "800.00"},
            {"label": "Income Tax", "amount": "400.00"},
        ],
        "total_deductions": "1200.00",
        "net_pay": "2800.00",
        "ytd_gross": "4000.00",
        "ytd_net": "2800.00",
    }
    assert (
        analyze_financial(
            "Payslip", clean_payslip, document_type="payslip", reference_date=date(2026, 6, 1)
        )
        == []
    )

    tampered_payslip = {
        "base_salary": "3500.00",
        "overtime": "250.00",
        "bonuses": "0.00",
        "gross_pay": "5000.00",  # base + overtime = 3750 != 5000
        "deductions": [{"label": "Tax", "amount": "500.00"}],
        "net_pay": "4980.00",  # 5000 - 500 = 4500 != 4980 AND deduction ratio < 1%
        "ytd_gross": "3000.00",  # < current gross 5000
        "ytd_net": "3500.00",  # > ytd_gross 3000 and < current net 4980
    }
    findings = analyze_financial(
        "Payslip", tampered_payslip, document_type="payslip", reference_date=date(2026, 6, 1)
    )
    _assert_rich_metadata(findings)
    assert len(findings) >= 4
    assert all(f.code == "PAYSLIP_MATH_MISMATCH" for f in findings)
    assert all(f.signal_family == "financial_math" for f in findings)


def test_calendar_and_date_sanity_checks() -> None:
    bad_dates = {
        "invoice_date": "2026-02-30",  # Non-existent calendar date
        "issue_date": "2030-01-15",  # Future issue date
        "expiry_date": "2028-01-15",  # <= issue_date
        "birth_date": "2029-05-01",  # >= expiry_date
    }
    findings = analyze_dates("Doc", bad_dates, reference_date=date(2026, 6, 1))
    _assert_rich_metadata(findings)
    by_code = {f.code: f for f in findings}
    assert "IMPOSSIBLE_CALENDAR_DATE" in by_code
    assert by_code["IMPOSSIBLE_CALENDAR_DATE"].signal_class == "hard"
    assert "FUTURE_ISSUE_DATE" in by_code
    assert "DATE_CHRONOLOGY_ERROR" in by_code
    assert "ID_DATE_CHRONOLOGY_ERROR" in by_code


# ---------------------------------------------------------------------------
# 3. Identity: IBAN/BIC, Regional Phone, Expanded ICAO 9303 MRZ, Tax/Company IDs
# ---------------------------------------------------------------------------


def _make_td1_mrz(
    doc_num: str = "12AB34567", dob: str = "900512", exp: str = "320512"
) -> list[str]:
    c_doc = compute_mrz_check_digit(doc_num)
    c_dob = compute_mrz_check_digit(dob)
    c_exp = compute_mrz_check_digit(exp)
    l1 = f"IDFRA{doc_num}{c_doc}<<<<<<<<<<<<<<<"
    opt2 = "<<<<<<<<<<<"
    comp = compute_mrz_check_digit(l1[5:30] + f"{dob}{c_dob}{exp}{c_exp}{opt2}")
    l2 = f"{dob}{c_dob}F{exp}{c_exp}FRA{opt2}{comp}"
    l3 = "DUPONT<<ALICE<<<<<<<<<<<<<<<<<"
    return [l1, l2, l3]


def _make_td2_mrz(is_visa: bool = False) -> list[str]:
    prefix = "V<" if is_visa else "I<"
    doc_num = "AB1234567"
    dob = "880315"
    exp = "310315"
    c_doc = compute_mrz_check_digit(doc_num)
    c_dob = compute_mrz_check_digit(dob)
    c_exp = compute_mrz_check_digit(exp)
    l1 = f"{prefix}FRADUPONT<<ALICE<<<<<<<<<<<<<<<<<<<"[:36]
    if is_visa:
        l2 = f"{doc_num}{c_doc}FRA{dob}{c_dob}F{exp}{c_exp}<<<<<<<<"
    else:
        opt = "<<<<<<<"
        comp = compute_mrz_check_digit(f"{doc_num}{c_doc}{dob}{c_dob}{exp}{c_exp}{opt}")
        l2 = f"{doc_num}{c_doc}FRA{dob}{c_dob}F{exp}{c_exp}{opt}{comp}"
    return [l1, l2]


def _make_mrv_a() -> list[str]:
    doc_num = "V98765432"
    dob = "920720"
    exp = "290720"
    c_doc = compute_mrz_check_digit(doc_num)
    c_dob = compute_mrz_check_digit(dob)
    c_exp = compute_mrz_check_digit(exp)
    l1 = "V<FRADUPONT<<ALICE<<<<<<<<<<<<<<<<<<<<<<<<<<"
    # Last char intentionally non-composite (MRV-A has optional data in cols 29-44, no composite CD)
    l2 = f"{doc_num}{c_doc}FRA{dob}{c_dob}F{exp}{c_exp}TOURISM<<<<<<<<<"
    return [l1, l2]


def test_mrz_all_five_icao_9303_formats_and_printed_cross_checks() -> None:
    common_fields = {
        "document_number": "12AB34567",
        "birth_date": "1990-05-12",
        "expiry_date": "2032-05-12",
        "nationality": "FR",
        "surname": "Dupont",
        "given_names": "Alice",
    }
    assert validate_mrz_lines(_make_td1_mrz(), common_fields, doc_name="IDCard") == []

    td2_fields = {
        "document_number": "AB1234567",
        "birth_date": "1988-03-15",
        "expiry_date": "2031-03-15",
        "nationality": "FRA",
        "surname": "DUPONT",
        "given_names": "ALICE",
    }
    assert validate_mrz_lines(_make_td2_mrz(is_visa=False), td2_fields, doc_name="TD2") == []
    assert validate_mrz_lines(_make_td2_mrz(is_visa=True), td2_fields, doc_name="MRVB") == []

    mrv_a_fields = {
        "document_number": "V98765432",
        "birth_date": "1992-07-20",
        "expiry_date": "2029-07-20",
        "nationality": "FRA",
        "surname": "DUPONT",
        "given_names": "ALICE",
    }
    assert validate_mrz_lines(_make_mrv_a(), mrv_a_fields, doc_name="MRVA") == []

    # Tampered nationality & surname & check digit
    bad_td1 = _make_td1_mrz()
    bad_td1[1] = bad_td1[1][:6] + ("9" if bad_td1[1][6] != "9" else "0") + bad_td1[1][7:]
    tampered_fields = {
        "document_number": "12AB34567",
        "birth_date": "1990-05-12",
        "expiry_date": "2032-05-12",
        "nationality": "DEU",
        "surname": "MARTIN",
        "given_names": "JEAN",
    }
    findings = validate_mrz_lines(bad_td1, tampered_fields, doc_name="IDCard")
    _assert_rich_metadata(findings)
    codes = {f.code for f in findings}
    assert "MRZ_CHECK_DIGIT_FAILED" in codes
    assert "MRZ_PRINTED_FIELD_MISMATCH" in codes
    assert all(f.signal_class == "hard" and f.signal_family == "identity_mrz" for f in findings)
    assert all(f.confidence == 0.96 for f in findings)


def test_deterministic_national_company_and_tax_id_validators() -> None:
    # French SIREN & SIRET (including La Poste exception)
    assert validate_fr_siren("732 829 320")
    assert not validate_fr_siren("732 829 321")
    assert validate_fr_siret("732 829 320 00074")
    assert not validate_fr_siret("732 829 320 00075")
    assert validate_fr_siret("356 000 000 00047")  # La Poste official Mod-5 exception

    # French TVA (Mod-97 key + valid SIREN: (12 + 3*(732829320 % 97)) % 97 == 44)
    key = (12 + 3 * (732829320 % 97)) % 97
    valid_fr_tva = f"FR{key:02d}732829320"
    assert validate_fr_tva(valid_fr_tva)
    assert not validate_fr_tva(f"FR{(key + 1) % 97:02d}732829320")

    # French NIR / INSEE (standard + Corsica 2A/2B)
    nir_body = 1850578006084
    nir_key = 97 - (nir_body % 97)
    assert validate_fr_nir(f"{nir_body}{nir_key:02d}")
    assert not validate_fr_nir(f"{nir_body}{(nir_key % 97) + 1:02d}")

    corsica_num = 1850519006084  # 2A -> 19
    corsica_key = 97 - (corsica_num % 97)
    assert validate_fr_nir(f"185052A006084{corsica_key:02d}")

    # EU VAT: DE, ES (NIF/NIE/CIF), IT, BE, NL (11-proef & Mod-97), LU, PT
    assert validate_eu_vat("DE136695976")
    assert not validate_eu_vat("DE136695977")

    assert validate_eu_vat("ESB12345674")  # CIF
    assert validate_eu_vat("ES00000000T")  # NIF (0 % 23 -> T)
    assert validate_eu_vat("ESX0000000T")  # NIE
    assert not validate_eu_vat("ES00000000A")

    assert validate_eu_vat("IT00743110157")
    assert not validate_eu_vat("IT00743110158")

    assert validate_eu_vat("BE0403019261")
    assert not validate_eu_vat("BE0403019262")

    assert validate_eu_vat("NL004495445B01")  # 11-proef
    assert validate_eu_vat("NL000099998B57")  # Post-2020 Mod-97 sole proprietor
    assert not validate_eu_vat("NL004495446B01")

    assert validate_eu_vat("LU26375245")  # 263752 % 89 == 45
    assert not validate_eu_vat("LU26375246")

    assert validate_eu_vat("PT501964843")
    assert not validate_eu_vat("PT501964844")

    # ISO 17442 LEI
    assert validate_lei("54930084UKLVMY22DS16")
    assert not validate_lei("54930084UKLVMY22DS17")

    # US ABA Routing
    assert validate_us_aba("021000021")
    assert not validate_us_aba("021000022")
    assert not validate_us_aba("991000021")  # invalid Federal Reserve prefix


def test_identity_detector_iban_bic_regional_phone_and_tax_ids() -> None:
    clean_doc = {
        "country": "FR",
        "iban": "DE89370400440532013000",
        "bic": "COBADEFFXXX",
        "phone": "06 12 34 56 78",  # Valid French national mobile using country="FR" hint
        "siren": "732829320",
        "siret": "73282932000074",
        "vat_number": "DE136695976",
        "lei": "54930084UKLVMY22DS16",
        "aba_routing": "021000021",
    }
    assert analyze_identity("CompanyDoc", clean_doc) == []

    bad_doc = {
        "country": "FR",
        "iban": "DE89370400440532013000",
        "bic": "BNPAFRPPXXX",  # Mismatches Commerzbank DE IBAN
        "phone": "0000000000",  # Invalid French national phone
        "siren": "732829321",
        "siret": "73282932000075",
        "fr_tva": "FR00732829320",
        "nir": "185057800608499",
        "eu_vat": "DE136695977",
        "lei": "54930084UKLVMY22DS17",
        "aba_routing": "021000022",
    }
    findings = analyze_identity("CompanyDoc", bad_doc)
    _assert_rich_metadata(findings)
    codes = {f.code for f in findings}
    assert {
        "IBAN_BIC_MISMATCH",
        "INVALID_PHONE",
        "INVALID_SIREN",
        "INVALID_SIRET",
        "INVALID_FR_TVA",
        "INVALID_FR_NIR",
        "INVALID_EU_VAT",
        "INVALID_LEI",
        "INVALID_ABA_ROUTING",
    }.issubset(codes)
    phone_finding = next(f for f in findings if f.code == "INVALID_PHONE")
    assert phone_finding.signal_class == "contextual"


# ---------------------------------------------------------------------------
# 4. Cross-Document Case Consistency
# ---------------------------------------------------------------------------


def test_cross_document_clean_banking_case_passes() -> None:
    case_docs = [
        {
            "document_type": "id_card",
            "holder_name": "DUPONT ALICE",
            "birth_date": "1990-05-12",
            "expiry_date": "2032-05-12",
        },
        {
            "document_type": "payslip",
            "employee_name": "Mme Alice Dupont",
            "birth_date": "1990-05-12",
            "employer_name": "Acme Technologies SAS",
            "iban": "FR76 3000 6000 0112 3456 7890 189",
            "pay_date": "2026-01-31",
            "net_pay": "2800.00",
            "ytd_gross": "4000.00",
        },
        {
            "document_type": "bank_statement",
            "account_holder": "Alice Dupont",
            "iban": "FR7630006000011234567890189",
            "statement_end_date": "2026-01-31",
            "transactions": [
                {
                    "date": "2026-01-30",
                    "type": "salary",
                    "description": "VIR SEPA SALAIRE ACME TECHNOLOGIES",
                    "credit": "2800.00",
                    "debit": "0.00",
                }
            ],
        },
    ]
    assert analyze_cross_document(case_docs) == []


def test_cross_document_detects_name_iban_employer_and_chronology_conflicts() -> None:
    case_docs = [
        {
            "document_type": "id_card",
            "holder_name": "ALICE DUPONT",
            "birth_date": "1990-05-12",
            "expiry_date": "2024-01-01",  # Expired before 2026 payslip/statement
        },
        {
            "document_type": "payslip",
            "doc_name": "Payslip_Jan",
            "employee_name": "JEAN-LUC MARTIN",  # Name mismatch
            "birth_date": "1985-11-03",  # Birth date contradiction
            "employer_name": "Global Finance Corp",
            "iban": "FR7630006000011234567890189",
            "pay_date": "2026-01-31",
            "net_pay": "3200.00",
            "ytd_gross": "5000.00",
        },
        {
            "document_type": "payslip",
            "doc_name": "Payslip_Feb",
            "employee_name": "JEAN-LUC MARTIN",
            "birth_date": "1985-11-03",
            "employer_name": "Global Finance Corp",
            "iban": "FR7630006000011234567890189",
            "pay_date": "2026-02-28",
            "net_pay": "3200.00",
            "ytd_gross": "4200.00",  # YTD regressed from Jan 5000 -> Feb 4200
        },
        {
            "document_type": "bank_statement",
            "account_holder": "ALICE DUPONT",
            "iban": "DE89370400440532013000",  # IBAN mismatch vs payslip
            "statement_end_date": "2026-02-28",
            "transactions": [
                {
                    "date": "2026-01-30",
                    "type": "salary",
                    "description": "VIR SEPA SALAIRE BAKERY PARIS",  # Employer mismatch
                    "credit": "3200.00",
                    "debit": "0.00",
                }
            ],
        },
    ]
    findings = analyze_cross_document(case_docs)
    _assert_rich_metadata(findings)
    by_code = {f.code: f for f in findings}
    assert "CROSS_DOC_NAME_MISMATCH" in by_code
    assert "CROSS_DOC_IBAN_MISMATCH" in by_code
    assert "CROSS_DOC_EMPLOYER_MISMATCH" in by_code
    assert "CROSS_DOC_CHRONOLOGY_CONFLICT" in by_code

    assert by_code["CROSS_DOC_NAME_MISMATCH"].signal_family == "cross_document"
    assert by_code["CROSS_DOC_IBAN_MISMATCH"].confidence == 0.88


# ---------------------------------------------------------------------------
# 5. Façade wiring (analyze_cross_field + backwards-compatible analyze_cross_field_logic)
# ---------------------------------------------------------------------------


def test_cross_field_facade_routes_bank_statement_and_case_documents() -> None:
    flat_statement = {
        "opening_balance": "500.00",
        "closing_balance": "1500.00",
        "transactions": [
            {"date": "2026-01-05", "credit": "100.00", "debit": "0.00", "balance": "1500.00"}
        ],
    }
    case_docs = [
        {"document_type": "id_card", "holder_name": "Alice Dupont"},
        {"document_type": "bank_statement", "account_holder": "Bob Martin"},
    ]
    findings = analyze_cross_field(
        flat_statement,
        document_type="bank_statement",
        case_documents=case_docs,
    )
    _assert_rich_metadata(findings)
    codes = {f.code for f in findings}
    assert "BANK_RUNNING_BALANCE_IMPOSSIBLE" in codes
    assert "CROSS_DOC_NAME_MISMATCH" in codes

    # Backwards-compatible alias behaves identically
    compat_findings = analyze_cross_field_logic(
        flat_statement,
        document_type="bank_statement",
        case_documents=case_docs,
    )
    assert [f.code for f in compat_findings] == [f.code for f in findings]
    assert math.isclose(compat_findings[0].confidence, findings[0].confidence)
