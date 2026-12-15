"""The check of each value against the printed text: numbers, dates, codes, rows and places."""

from typing import Any

import pytest

from repody_common.document_templates import SchemaField
from repody_idp.extraction.checks import check_values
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


@pytest.mark.parametrize("value", [0, 3, 99, True, None, "n/a", float("nan")])
def test_a_number_that_proves_nothing_is_left_out(value: Any) -> None:
    assert _check("number", value, "nothing here") is None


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
    assert _check("verbatim-string", "Klein Charpentier", "Kleln Charpentier") is None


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
        "rows[0].total": {"status": "confirmed", "source": "pdf_text", "page": 1, "box": BOX},
        "rows[1].total": {"status": "mismatch", "source": None, "page": None, "box": None},
        # Printed twice on page 2: the page is known, the place is not.
        "seller.id": {"status": "confirmed", "source": "ocr", "page": 2, "box": None},
    }


def test_text_that_cannot_be_trusted_never_calls_a_value_wrong() -> None:
    # A page was not read.
    assert _check("number", 1418.9, "418,90", complete=False) == "not_checked"
    # More values missed than found: a script the OCR cannot read, or scrambled fonts.
    assert _check("number", 1418.9, "اطظخ", others=0) == "not_checked"
