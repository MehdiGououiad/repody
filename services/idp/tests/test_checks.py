"""The check of each value against the printed text: numbers, dates, codes, rows and places."""

from typing import Any

import pytest

from repody_common.document_templates import SchemaField
from repody_idp.extraction.checks import check_values, with_printed_signs
from repody_idp.extraction.printed import Line

BOX = (0.1, 0.2, 0.3, 0.25)


def _check(
    kind: str, value: Any, *printed: str, complete: bool = True, others: int = 1
) -> str | None:
    """The status of one value, next to ``others`` values that are printed."""
    anchors = [SchemaField(name=f"anchor{n}", template_type="number") for n in range(others)]
    values = {f"anchor{n}": 7000 + n for n in range(others)}
    lines = [Line(text, 1, "ocr", BOX) for text in (*printed, *map(str, values.values()))]
    schema = [SchemaField(name="value", template_type=kind), *anchors]
    checks = check_values(schema, {"value": value, **values}, lines, complete=complete)
    return checks["value"].status if "value" in checks else None


@pytest.mark.parametrize(
    ("value", "printed"),
    [
        (1418.9, "1 418,90 EUR"),
        (1418.9, "1\u202f418,90"),
        (1418.9, "1,418.90"),
        (1418.9, "1.418,90"),
        (1418.9, "1'418.90"),
        (1234567.89, "1 234 567,89"),
        (-60000, "-60.000"),
        (1.234, "1.234 kg"),
        (1234, "1.234 DH"),
        (1627.01, "5 1 627,01"),  # quantity and price in one line
        (20.5, "TVA 20,5 %"),
        (0.205, "TVA 20,5 %"),
        (1418.9, "١٬٤١٨٫٩٠"),  # noqa: RUF001
        ("1 418,90", "1418.90"),
    ],
)
def test_an_amount_is_found_however_it_is_printed(value: Any, printed: str) -> None:
    assert _check("number", value, printed) == "confirmed"


@pytest.mark.parametrize(
    ("value", "printed"),
    [
        (418.9, "1 418,90"),  # the model dropped the thousands
        (1418.9, "1 418,96"),
        (141890, "1 418,90"),
        (1418.9, "11 418,90"),
    ],
)
def test_a_misread_amount_is_a_mismatch(value: Any, printed: str) -> None:
    assert _check("number", value, printed) == "mismatch"


@pytest.mark.parametrize(
    "printed",
    [
        "-170,21 €",
        "\u2212170,21",
        "- 170,21 €",
        "-€170.21",
        "170,21-",
        "170,21- €",
        "(170,21)",
        "(170,21 €)",
        "Avoir - 170,21 €",
        "2 -85,11 -170,21",
    ],
)
def test_an_amount_must_have_the_sign_the_page_gives_it(printed: str) -> None:
    assert _check("number", -170.21, printed) == "confirmed"
    assert _check("number", 170.21, printed) == "mismatch"
    assert _check("number", "170,21", printed) == "mismatch"
    # Another place prints it without a minus: both readings are on the page.
    assert _check("number", 170.21, printed, "Net 170,21") == "confirmed"


@pytest.mark.parametrize(
    ("value", "printed"),
    [
        (2024, "Exercice - 2024"),
        (2024, "INV-2024"),
        (2024, "Période (2024)"),
        (170.21, "100,00 - 170,21"),  # a range, or two columns
        (170.21, "170,21 - 200,00"),
        (170.21, "REF-170,21"),
        (170.21, "(soit 170,21 €)"),
        (20.5, "(20,5 %)"),
        (12.5, "Remise -12,5 %"),  # a discount is written with or without a minus
        (-12.5, "Remise 12,5 %"),
    ],
)
def test_a_dash_or_bracket_that_is_no_minus_changes_nothing(value: Any, printed: str) -> None:
    assert _check("number", value, printed) == "confirmed"


def test_a_minus_only_one_source_saw_counts() -> None:
    schema = [SchemaField(name=name, template_type="number") for name in ("total", "anchor")]
    lines = [
        Line("-170,21", 1, "pdf_text", BOX),
        Line("170,21", 1, "ocr", BOX),  # OCR can lose a thin dash
        Line("7000", 1, "pdf_text", BOX),
        Line("7000", 1, "ocr", BOX),
    ]

    def total(value: float) -> tuple[str, str | None]:
        values = {"total": value, "anchor": 7000}
        check = check_values(schema, values, lines, complete=True, ocr_pages={1})["total"]
        return check.status, check.reason

    assert total(-170.21) == ("confirmed", None)
    assert total(170.21) == ("mismatch", "sign")
    assert total(170.22) == ("mismatch", None)


@pytest.mark.parametrize(
    ("value", "status"),
    [
        ("FR40 8230 2004 6303 1310 5161 208", "confirmed"),
        ("MA64 0115 1900 0001 2050 0053 4921", "confirmed"),  # not in the SWIFT registry
        ("011 519 0000012050005349 21", "confirmed"),  # a RIB
        ("011 519 0000012050005349 22", "mismatch"),
        ("FR27514868827", "mismatch"),  # a VAT number
        ("FR40 8230 2004 6303 1310 5161 209", "mismatch"),
    ],
)
def test_an_iban_needs_valid_check_digits(value: str, status: str) -> None:
    assert _check("iban", value, f"N° {value}") == status


CREDIT_NOTE = [
    SchemaField(name="total", template_type="number"),
    SchemaField(name="vat_rate", template_type="number"),
    SchemaField(name="terms", template_type="integer"),
    SchemaField(
        name="lines",
        template_type="object-array",
        children=[
            SchemaField(name="label"),
            SchemaField(name="price", template_type="number"),
            SchemaField(name="amount", template_type="number"),
        ],
    ),
]


@pytest.mark.parametrize(
    "style", ["({})", "{} CR", "{}CR", "{}-", "-{}", "({} €)", "(R{})", "-N$ {}", "-R {}"]
)
def test_a_credit_note_has_the_signs_its_page_prints(style: str) -> None:
    def printed(amount: str) -> str:
        return style.format(amount)

    lines = [
        Line(text, 1, "pdf_text")
        for text in (
            "183,33",
            printed("183,33"),
            "100,00",
            printed("300,00"),
            "TVA 5,50 %",
            "Paiement 30 jours",
            printed("509,91"),
        )
    ]
    rows = [
        {"label": None, "price": 183.33, "amount": 183.33},  # one unit: printed both ways
        {"label": None, "price": 100, "amount": 300},
    ]
    read: dict[str, Any] = {"total": 509.91, "vat_rate": 5.5, "terms": 30, "lines": rows}
    values = with_printed_signs(CREDIT_NOTE, read, lines)
    assert (values["total"], values["vat_rate"], values["terms"]) == (-509.91, 5.5, 30)
    assert [(row["price"], row["amount"]) for row in values["lines"]] == [
        (183.33, -183.33),
        (100, -300),
    ]
    checks = check_values(CREDIT_NOTE, values, lines, complete=True, credit_note=True)
    assert {check.status for check in checks.values()} == {"confirmed"}


def test_a_credit_note_printed_without_a_sign_keeps_its_amounts() -> None:
    read: dict[str, Any] = {"total": 509.91, "vat_rate": None, "terms": "n/a", "lines": None}
    lines = [Line("Total 509,91", 1, "pdf_text")]
    assert with_printed_signs(CREDIT_NOTE, read, lines) == read


def test_a_person_looks_when_nothing_tells_the_price_from_the_amount() -> None:
    lines = [Line(text, 1, "pdf_text") for text in ("183,33", "(183,33)", "(220,00)")]
    rows = [{"label": None, "price": 183.33, "amount": 183.33}]
    read: dict[str, Any] = {"total": 220, "vat_rate": None, "terms": None, "lines": rows}
    values = with_printed_signs(CREDIT_NOTE, read, lines)
    assert (values["total"], values["lines"]) == (-220, rows)
    checks = check_values(CREDIT_NOTE, values, lines, complete=True, credit_note=True)
    assert {key: (check.status, check.reason) for key, check in checks.items()} == {
        "total": ("confirmed", None),
        "lines[0].price": ("not_checked", "sign"),
        "lines[0].amount": ("not_checked", "sign"),
    }


def test_cr_is_a_minus_on_a_credit_note_only() -> None:
    assert _check("number", 170.21, "Virement 170,21 CR") == "confirmed"


@pytest.mark.parametrize("value", [True, None, "n/a", float("nan")])
def test_what_is_not_a_number_is_left_out(value: Any) -> None:
    assert _check("number", value, "nothing here") is None


@pytest.mark.parametrize(
    ("printed", "status"),
    [("10 jours", None), ("de dix jours", "not_checked"), ("le 12/10/2023", "not_checked")],
)
def test_a_small_number_printed_nowhere_but_in_a_date_needs_a_person(
    printed: str, status: str | None
) -> None:
    # Found, it proves nothing: small numbers are all over a page.
    assert _check("integer", 10, printed) == status


@pytest.mark.parametrize(
    "printed",
    [
        "25/03/2024",
        "25.03.24",
        "2024-03-25",
        "03/25/2024",
        "Le 25 mars 2024",
        "March 25, 2024",
        "25 مارس 2024",
    ],
)
def test_a_date_is_found_however_it_is_printed(printed: str) -> None:
    assert _check("date", "2024-03-25", printed) == "confirmed"
    assert _check("date", "2024-03-26", printed) == "mismatch"


def test_codes_must_match_whole_and_names_are_only_located() -> None:
    assert _check("verbatim-string", "F-2024/0286", "Facture n° F 20240286") == "confirmed"
    assert _check("verbatim-string", "F2024028", "F20240286") == "mismatch"
    iban = "FR40 8230 2004 6303 1310 5161 208"
    assert _check("iban", iban.replace(" ", ""), f"IBAN : {iban}") == "confirmed"
    assert _check("iban", iban[:-1] + "9", iban) == "mismatch"
    assert _check("verbatim-string", "Société Générale", "SOCIETE GENERALE SA") == "confirmed"


def test_a_name_printed_nowhere_needs_a_person() -> None:
    name = "Klein Charpentier"
    assert _check("verbatim-string", name, "Kleln Charpentier") == "not_checked"
    assert _check("verbatim-string", name, "M. KLEIN", "Charpentier S.A.") is None  # two lines
    assert _check("string", name, "nothing here") is None  # not copied from the page


@pytest.mark.parametrize(
    ("kind", "value", "printed"),
    [
        ("number", 1455.73, "1 455, 73 €"),
        ("number", 591.74, "591, 74 € 1 183, 48 €"),
        ("verbatim-string", "42074353689602", "SIRET42074353689602- TVA"),
        ("verbatim-string", "INV-001598", "NuméroINV-001598, établie le 16 mai"),
        ("verbatim-string", "FR67695587568", "R67695587568 |IBAN"),
    ],
)
def test_an_ocr_slip_that_keeps_every_digit_is_not_a_mismatch(
    kind: str, value: Any, printed: str
) -> None:
    assert _check(kind, value, printed) == "confirmed"


@pytest.mark.parametrize(
    ("kind", "value", "printed"),
    [
        ("number", 455.73, "1 455, 73 €"),
        ("number", 12.34, "12, 34.50"),
        ("verbatim-string", "2074353689602", "SIRET42074353689602"),
        ("verbatim-string", "20240286", "F20240286"),  # a prefix of the code, not a label
        ("verbatim-string", "BR67695587568", "FR67695587568"),
        ("verbatim-string", "R67695587568", "TVAFR67695587568"),
        ("verbatim-string", "R67695587568", "intracommunautaireFR67695587568"),
        ("iban", "FR34308777525693117S8984180", "FR3430877752569311758984180"),
    ],
)
def test_a_wrong_character_stays_a_mismatch_next_to_ocr_slips(
    kind: str, value: Any, printed: str
) -> None:
    assert _check(kind, value, printed) == "mismatch"


def test_types_without_a_printed_form_have_no_check() -> None:
    assert _check("currency", "EUR", "EUR") is None
    assert _check("string", "a summary", "a summary") is None


def test_each_row_value_has_its_own_check_and_place() -> None:
    schema = [
        SchemaField(
            name="rows",
            template_type="object-array",
            children=[SchemaField(name="total", template_type="number")],
        ),
        SchemaField(
            name="seller",
            template_type="object",
            children=[SchemaField(name="id", template_type="verbatim-string")],
        ),
    ]
    values = {"rows": [{"total": 150.5}, {"total": 250.5}, "broken"], "seller.id": "ICE 001234"}
    lines = [
        Line("150,50", 1, "pdf_text", BOX),
        Line("ICE : 001234", 2, "ocr", BOX),
        Line("ICE 001234", 2, "ocr", (0.5, 0.5, 0.6, 0.6)),
    ]
    checks = check_values(schema, values, lines, complete=True)
    assert {key: check.model_dump() for key, check in checks.items()} == {
        "rows[0].total": {
            "status": "confirmed",
            "reason": None,
            "source": "pdf_text",
            "page": 1,
            "box": BOX,
        },
        "rows[1].total": {
            "status": "mismatch",
            "reason": None,
            "source": None,
            "page": None,
            "box": None,
        },
        # Printed twice on page 2: the page is known, the place is not.
        "seller.id": {
            "status": "confirmed",
            "reason": None,
            "source": "ocr",
            "page": 2,
            "box": None,
        },
    }


def test_text_that_cannot_be_trusted_never_calls_a_value_wrong() -> None:
    # A page was not read.
    assert _check("number", 1418.9, "418,90", complete=False) == "not_checked"
    # More values missed than found: a script the OCR cannot read, or scrambled fonts.
    assert _check("number", 1418.9, "اطظخ", others=0) == "not_checked"


def _check_digital(seen: list[str], *, ocr_pages: frozenset[int] = frozenset({1})) -> str:
    """The status of a total the PDF's own text has, when OCR reads ``seen`` on its page."""
    own = ["Total 1 418,90", "HT 1 182,42", "TVA 236,48"]
    lines = [Line(text, 1, "pdf_text", BOX) for text in own]
    lines += [Line(text, 1, "ocr", BOX) for text in seen]
    schema = [SchemaField(name="total", template_type="number")]
    checks = check_values(schema, {"total": 1418.9}, lines, complete=True, ocr_pages=ocr_pages)
    return checks["total"].status


def test_the_pdf_text_alone_does_not_confirm_a_value_on_a_page_ocr_can_read() -> None:
    assert _check_digital(["Total 1 418,90", "HT 1 182,42", "TVA 236,48"]) == "confirmed"
    assert _check_digital(["Total 9 418,90", "HT 1 182,42", "TVA 236,48"]) == "mismatch"
    # Every figure differs from what the page shows.
    assert _check_digital(["Total 9 418,90", "HT 7 848,25", "TVA 1 570,65"]) == "mismatch"


def test_the_pdf_text_counts_where_ocr_proves_nothing() -> None:
    assert _check_digital(["Total", "HT"]) == "confirmed"  # figures OCR cannot read
    assert _check_digital([], ocr_pages=frozenset()) == "confirmed"  # a page it did not read


def test_hidden_dummy_numbers_cannot_disarm_visual_verification() -> None:
    """DIST-05 regression: injecting 12+ hidden numbers into pdf_text must NOT disarm _hidden()."""
    schema = [
        SchemaField(name="total", template_type="number"),
        SchemaField(name="iban", template_type="iban"),
        SchemaField(name="currency", template_type="currency"),
    ]
    visible_ocr = [
        Line("Facture INV-2026-0042", 1, "ocr", BOX),
        Line("Date: 15/12/2026", 1, "ocr", BOX),
        Line("Total TTC: 9 500,00 EUR", 1, "ocr", BOX),
        Line("IBAN: FR76 3000 6000 0112 3456 7890 189", 1, "ocr", BOX),
    ]
    hidden_pdf = [
        Line("Facture INV-2026-0042", 1, "pdf_text", BOX),
        Line("Date: 15/12/2026", 1, "pdf_text", BOX),
        Line("Total TTC: 9 500,00 EUR", 1, "pdf_text", BOX),
        Line("IBAN: FR76 3000 6000 0112 3456 7890 189", 1, "pdf_text", BOX),
        # Attacker-injected white-on-white dummy numbers + forged total/IBAN/currency:
        Line(" ".join(str(5001 + i) for i in range(20)), 1, "pdf_text", BOX),
        Line("Total 100,00 USD IBAN DE89 3704 0044 0532 0130 00", 1, "pdf_text", BOX),
    ]
    forged_values = {
        "total": 100.0,
        "iban": "DE89370400440532013000",
        "currency": "USD",
    }
    checks = check_values(
        schema, forged_values, [*visible_ocr, *hidden_pdf], complete=True, ocr_pages={1}
    )
    assert checks["total"].status == "mismatch"
    assert checks["iban"].status == "mismatch"
    assert checks["currency"].status == "mismatch"


def test_an_ocr_slip_in_a_code_does_not_count_against_the_pdf_text() -> None:
    lines = [
        Line("TVA FR78420743536", 1, "pdf_text", BOX),
        Line("TVA R78420743536", 1, "ocr", BOX),
    ]
    schema = [SchemaField(name="vat", template_type="verbatim-string")]
    values = {"vat": "FR78420743536"}
    checks = check_values(schema, values, lines, complete=True, ocr_pages={1})
    assert (checks["vat"].status, checks["vat"].source) == ("confirmed", "pdf_text")


def test_rows_that_come_back_more_often_than_printed_are_a_mismatch() -> None:
    rows = SchemaField(
        name="rows",
        template_type="object-array",
        children=[
            SchemaField(name="label", template_type="verbatim-string"),
            SchemaField(name="debit", template_type="number"),
        ],
    )
    cash, card = {"label": "CASH", "debit": 150.5}, {"label": "CARD", "debit": 250.5}
    # The statement prints CASH twice and CARD once; both readings saw every line.
    lines = [
        Line(text, 1, source, BOX)
        for source in ("pdf_text", "ocr")
        for text in ("CASH", "150,50", "CARD", "250,50", "CASH", "150,50")
    ]
    values = {"rows": [cash, card, cash, cash, card]}
    checks = check_values([rows], values, lines, complete=True, ocr_pages={1})
    wrong = {key for key, check in checks.items() if check.status == "mismatch"}
    assert wrong == {"rows[3].label", "rows[3].debit", "rows[4].label", "rows[4].debit"}


@pytest.mark.parametrize(
    ("value", "printed", "status"),
    [
        ("NZD", "Total N$ 1,200.00", "mismatch"),
        ("NAD", "Total N$ 1,200.00", None),
        ("N", "Total N$ 1,200.00", "mismatch"),  # no currency at all
        ("MAD", "Total 1 200,00 DH", None),
        ("EUR", "Total 1 200,00 DHS", "mismatch"),
        ("USD", "Total 1 200,00 EUR", "mismatch"),
        ("USD", "EUR -1,200.00", "mismatch"),
        ("USD", "Total 1 200,00 EUR, or USD 1 290.00", None),
        ("CAD", "Total $ 1,200.00", None),  # a bare dollar fits several
        ("ZAR", "Total R 1 200,00", None),
        ("EUR", "ALL 3 ITEMS, TOP 10", None),  # words, though both are currencies
        ("EUR", "Total 1 200,00 TTC", None),
        ("SAR", "1200", None),  # nothing printed says which
    ],
)
def test_a_currency_the_page_contradicts_is_a_mismatch(
    value: str, printed: str, status: str | None
) -> None:
    assert _check("currency", value, printed) == status


def _dated(value: str, currency: str | None, *printed: str) -> tuple[str, str | None, int | None]:
    schema = [
        SchemaField(name="day", template_type="date"),
        SchemaField(name="currency", template_type="currency"),
    ]
    lines = [Line(text, 1, "ocr", BOX) for text in printed]
    values = {"day": value, "currency": currency}
    check = check_values(schema, values, lines, complete=True)["day"]
    return check.status, check.reason, check.page


def test_a_date_that_reads_two_ways_follows_the_documents_other_dates() -> None:
    doubtful = ("not_checked", "day_month", 1)  # and where it is printed
    confirmed = ("confirmed", None, 1)
    assert _dated("2026-11-05", "USD", "05/11/2026", "25/10/2026") == confirmed
    assert _dated("2026-05-11", "USD", "05/11/2026", "25/10/2026") == doubtful
    assert _dated("2026-05-11", "USD", "05/11/2026", "10/25/2026") == confirmed
    assert _dated("2026-11-05", "EUR", "05/11/2026", "10/25/2026") == doubtful


def test_a_date_that_reads_two_ways_follows_the_currency() -> None:
    doubtful, confirmed = ("not_checked", "day_month", 1), ("confirmed", None, 1)
    assert _dated("2026-11-05", "USD", "05/11/2026") == doubtful
    assert _dated("2026-05-11", "USD", "05/11/2026") == doubtful  # invoices in dollars do both
    assert _dated("2026-05-11", "MAD", "05/11/2026") == doubtful
    assert _dated("2026-11-05", "MAD", "05/11/2026") == confirmed
    assert _dated("2026-05-11", None, "05/11/2026") == confirmed  # nothing tells
    assert _dated("2026-05-05", "USD", "05/05/2026") == confirmed  # one way only


def test_a_date_also_printed_in_one_way_only_is_sure() -> None:
    assert _dated("2026-11-05", "USD", "05/11/2026 5 novembre 2026")[0] == "confirmed"


@pytest.mark.parametrize(
    ("printed", "status"),
    [
        ("IBAN : FR40 8230 2004 6303 1310 5161 208 BIC AGRIFRPP", "mismatch"),
        ("RIB 011 519 0000012050005349 21", "mismatch"),
        ("N° TVA FR27514868827", None),
        ("IBAN : FR40 8230 2004 6303 1310 5161 209", None),  # not valid: maybe not an IBAN
    ],
)
def test_an_empty_iban_is_missing_when_one_is_printed(printed: str, status: str | None) -> None:
    schema = [SchemaField(name="seller_iban", template_type="iban")]
    checks = check_values(
        schema, {"seller_iban": None}, [Line(printed, 2, "ocr", BOX)], complete=True
    )
    assert (checks["seller_iban"].status if checks else None) == status
    if checks:
        assert (checks["seller_iban"].reason, checks["seller_iban"].page) == ("missing", 2)


def test_an_iban_another_field_holds_is_not_missing() -> None:
    iban = "FR40 8230 2004 6303 1310 5161 208"
    schema = [SchemaField(name=name, template_type="iban") for name in ("seller", "buyer")]
    values = {"seller": iban.replace(" ", ""), "buyer": None}
    assert "buyer" not in check_values(schema, values, [Line(iban, 1, "ocr", BOX)], complete=True)
