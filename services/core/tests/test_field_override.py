"""A maker's correction changes exactly one value and never reshapes the extracted data."""

import pytest

from repody_core.app.approvals import apply_field_override
from repody_core.schemas.errors import InvalidInputError

_DATA = {
    "invoice": {"total": "120.00", "line_items": [{"amount": "100.00"}, {"amount": "20.00"}]},
    "tags": ["a", "b"],
}


def test_a_nested_field_is_replaced() -> None:
    updated, before = apply_field_override(_DATA, "invoice.total", "125.00")
    assert (before, updated["invoice"]["total"]) == ("120.00", "125.00")
    assert _DATA["invoice"]["total"] == "120.00"  # the input is not changed


def test_an_item_inside_a_list_is_replaced_and_the_list_kept() -> None:
    updated, before = apply_field_override(_DATA, "invoice.line_items.1.amount", "25.00")
    assert before == "20.00"
    assert updated["invoice"]["line_items"] == [{"amount": "100.00"}, {"amount": "25.00"}]
    updated, before = apply_field_override(_DATA, "tags.0", "z")
    assert (before, updated["tags"]) == ("a", ["z", "b"])


def test_a_field_the_extraction_missed_can_be_added() -> None:
    updated, before = apply_field_override(_DATA, "invoice.currency", "EUR")
    assert (before, updated["invoice"]["currency"]) == (None, "EUR")


@pytest.mark.parametrize(
    "path",
    [
        "",
        "invoice..total",
        "missing.total",  # a parent that doesn't exist is not created
        "invoice.line_items.2.amount",  # out of range
        "invoice.line_items.first",  # a list takes an index
        "invoice.total.cents",  # inside a single value
    ],
)
def test_a_path_that_does_not_resolve_is_refused(path: str) -> None:
    with pytest.raises(InvalidInputError) as raised:
        apply_field_override(_DATA, path, "x")
    assert raised.value.status_code == 422
