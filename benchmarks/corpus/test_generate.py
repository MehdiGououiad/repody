"""The generated ground truth must be self-consistent and match what the page shows."""

from __future__ import annotations

import random
import re
from decimal import Decimal

import pytest
from generate import KINDS, fr_amount, fr_iban, ma_amount, ma_rib_iban, page, siren

SEEDS = range(5)


def iban_ok(iban: str) -> bool:
    moved = iban[4:] + iban[:4]
    return int("".join(str(int(c, 36)) for c in moved)) % 97 == 1


def luhn_ok(number: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(number)):
        d = int(ch) * (2 if i % 2 else 1)
        total += d - 9 if d > 9 else d
    return total % 10 == 0


def first(values: list[str]) -> Decimal:
    return Decimal(values[0])


def docs(kind: str):
    for seed in SEEDS:
        rng = random.Random(seed)  # noqa: S311 - test data
        yield from (KINDS[kind](rng, i) for i in range(3))


def test_identifiers_have_valid_check_digits() -> None:
    rng = random.Random(7)  # noqa: S311 - test data
    for _ in range(200):
        assert iban_ok(fr_iban(rng))
        assert iban_ok(ma_rib_iban(rng))
        assert luhn_ok(siren(rng))
    assert len(fr_iban(rng)) == 27
    assert len(ma_rib_iban(rng)) == 28


def test_french_amount_format() -> None:
    nnbsp = "\N{NARROW NO-BREAK SPACE}"
    assert fr_amount(Decimal("1234567.5")) == f"1{nnbsp}234{nnbsp}567,50 €"
    assert fr_amount(Decimal("-62.07"), "") == "-62,07"


@pytest.mark.parametrize("kind", ["fr-invoice", "ma-invoice"])
def test_invoice_totals_add_up(kind: str) -> None:
    for doc in docs(kind):
        x = doc.expected
        lines = sum((first(row["line_total"]) for row in x["line_items"]), Decimal(0))
        assert lines == first(x["subtotal"])
        assert first(x["subtotal"]) + first(x["tax_amount"]) == first(x["total"])
        for row in x["line_items"]:
            q, u, t = first(row["quantity"]), first(row["unit_price"]), first(row["line_total"])
            assert abs(q * u) == abs(t)


def test_payslip_net_adds_up() -> None:
    for doc in docs("fr-payslip"):
        x = doc.expected
        assert first(x["gross_pay"]) - first(x["other_deductions"]) - first(x["tax"]) == first(
            x["net_pay"]
        )
        assert x["period_start"][0] < x["period_end"][0]


@pytest.mark.parametrize("kind", [kind for kind in KINDS if kind.endswith("statement")])
def test_statement_balances_carry(kind: str) -> None:
    for doc in docs(kind):
        x = doc.expected
        closing = first(x["opening_balance"]) + first(x["total_credits"]) - first(x["total_debits"])
        assert closing == first(x["closing_balance"])
        for column, total in (("debit", "total_debits"), ("credit", "total_credits")):
            assert sum(first(row[column]) for row in x["transactions"] if row[column]) == first(
                x[total]
            )
        assert iban_ok(x["iban"][0])


@pytest.mark.parametrize("kind", list(KINDS))
def test_page_shows_every_identifier(kind: str) -> None:
    """Each expected identifier or name appears verbatim in the HTML the model will see."""
    for doc in docs(kind):
        text = page(doc)
        for field in (
            "invoice_number",
            "seller_tax_id",
            "employee_id",
            "account_holder",
            "buyer_name",
        ):
            if field in doc.expected:
                assert any(v in text for v in doc.expected[field]), (doc.id, field)


@pytest.mark.parametrize("kind", list(KINDS))
def test_page_shows_the_expected_amounts(kind: str) -> None:
    """The totals the model must read are printed with the values stored as ground truth."""
    for doc in docs(kind):
        text = page(doc)
        for field in ("total", "tax_amount", "net_pay", "gross_pay", "closing_balance"):
            if field not in doc.expected:
                continue
            value = first(doc.expected[field])
            shown = {
                fr_amount(value),
                fr_amount(value, ""),
                ma_amount(value, False),
                ma_amount(value, True),
            }
            assert any(s in text for s in shown), (doc.id, field, value)


@pytest.mark.parametrize("kind", [k for k in KINDS if k.startswith("ma-")])
def test_eastern_numbers_are_forced_left_to_right(kind: str) -> None:
    """Arabic-Indic number groups sit inside <bdo dir=ltr> (see generate.ltr)."""
    for doc in docs(kind):
        text = page(doc)
        outside = re.sub(r"<bdo dir=\"ltr\">[^<]*</bdo>", "", text)
        assert not re.search(r"[\u0660-\u0669][\s\u066b\u066c/]+[\u0660-\u0669]", outside), doc.id
