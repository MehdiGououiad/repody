# ruff: noqa: RUF001 - Arabic digits and separators are what is tested
"""The IDP scorer: a wrong comparison would report fake errors or hide real ones."""

from decimal import Decimal

import pytest
from evaluate import iso_date, matches, number, score, unconfirmed


@pytest.mark.parametrize(
    ("printed", "value"),
    [
        ("1 234,56", "1234.56"),
        ("1,234.56", "1234.56"),
        ("1.234,56 €", "1234.56"),
        ("۱٬۲۳۴٫۵۶", "1234.56"),
        ("١٢٣٤٫٥", "1234.5"),
        ("-60.000", "-60000"),
        ("60.000", "60000"),
        ("12.5", "12.5"),
        ("21,631.00", "21631.00"),
        (465.96, "465.96"),
        (3, "3"),
        ("1 066,83", "1066.83"),
    ],
)
def test_numbers_are_read_as_printed(printed: object, value: str) -> None:
    assert number(printed) == Decimal(value)


@pytest.mark.parametrize("printed", [None, "", "n/a", True])
def test_no_number(printed: object) -> None:
    assert number(printed) is None


@pytest.mark.parametrize(
    ("printed", "iso"),
    [
        ("2025-09-25", "2025-09-25"),
        ("25/9/2025", "2025-09-25"),
        ("۲۵/۹/۲۰۲۵", "2025-09-25"),
        ("01.03.2025", "2025-03-01"),
        ("31/02/2025", None),
        ("March 1", None),
    ],
)
def test_dates_are_day_first(printed: str, iso: str | None) -> None:
    assert iso_date(printed) == iso


def test_fields_compare_by_kind() -> None:
    assert matches("total", "21 631,00", [21631.0])
    assert not matches("total", "21 631,01", [21631.0])
    assert matches("issue_date", "2025-03-01", ["2025-03-01", "1/3/2025"])
    assert matches("seller_iban", "MA73 8045 3054 2467 4100 36", ["MA73804530542467410036"])
    assert not matches("invoice_number", "INV-47819", ["INV-47818"])
    assert matches("seller_name", "Oasis Contracting L.L.C.", ["Oasis Contracting LLC"])
    assert not matches("seller_name", "Riyadh Services", ["Oasis Contracting LLC"])
    assert matches("line_items.unit_price", "260,49", [260.49])


def test_score_outcomes_and_flags() -> None:
    expected = {
        "total": [100.0],
        "net_pay": [50.0],
        "issue_date": ["2025-01-01"],
        "line_items": [{"quantity": [1]}, {"quantity": [2]}],
    }
    fields = {
        "total": "100.00",
        "net_pay": 51,
        "issue_date": None,
        "line_items": [{"quantity": 1}, {"quantity": 3}, {"quantity": 9}],
    }
    report = {
        "checks": {
            "total": {"status": "confirmed"},
            "net_pay": {"status": "mismatch"},
            "line_items[1].quantity": {"status": "not_checked"},
        }
    }
    flagged = set(unconfirmed(report))
    rows = {(r["field"], r["outcome"], r["flagged"]) for r in score(expected, fields, flagged)}
    assert rows == {
        ("total", "correct", False),
        ("net_pay", "wrong", True),
        ("issue_date", "missing", False),
        ("line_items.quantity", "correct", False),
        ("line_items.quantity", "wrong", True),
        ("line_items.extra_row", "invented", False),
    }
