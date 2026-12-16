from repody_core.domain.case_contents import (
    correct_case_contents,
    read_case_contents,
    search_terms,
)

EXTRACTED = {
    "invoice_1": {
        "supplier": "Société  Générale",
        "note": None,
        "total": 1234.5,
        "iban": "FR76 3000 4000 0312 3456 7890 143",
        "lines": [{"label": "Café en grains", "amount": 12}],
        "date": "2026-11-03",
    }
}


def _finds(query: str) -> bool:
    text = read_case_contents(EXTRACTED).search_text
    return any(term in text for term in search_terms(query))


def test_the_headline_is_the_first_filled_values_of_the_template() -> None:
    headline = read_case_contents(EXTRACTED).headline
    assert [(item.field, item.value) for item in headline] == [
        ("supplier", "Société Générale"),
        ("total", "1234.5"),
        ("iban", "FR76 3000 4000 0312 3456 7890 143"),
    ]


def test_a_search_finds_values_however_they_are_typed() -> None:
    for query in (
        "societe generale",
        "SOCIÉTÉ",
        "1234.50",
        "1 234,50",
        "FR7630004000",
        "fr76 3000 4000",
        "café",
        "2026-11",
    ):
        assert _finds(query), query
    assert not _finds("bnp")


def test_a_correction_changes_the_value_and_keeps_the_fields() -> None:
    headline = read_case_contents(EXTRACTED).headline
    changed = {**EXTRACTED["invoice_1"], "supplier": "BNP", "total": None, "added": 1}
    corrected = {"invoice_1": dict(sorted(changed.items()))}  # as JSONB gives it back
    contents = correct_case_contents(headline, EXTRACTED, corrected)
    assert [(item.field, item.value) for item in contents.headline] == [
        ("supplier", "BNP"),
        ("iban", "FR76 3000 4000 0312 3456 7890 143"),
    ]
    assert [*contents.extracted["invoice_1"]] == [*EXTRACTED["invoice_1"], "added"]
    assert "bnp" in contents.search_text
    assert "societe" not in contents.search_text
