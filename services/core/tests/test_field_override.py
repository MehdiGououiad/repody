"""A maker's correction changes exactly one value and never reshapes the extracted data."""

from copy import deepcopy
from typing import Any

import pytest
from pydantic import ValidationError

from repody_core.app.approvals import apply_field_override
from repody_core.domain.errors import InvalidInputError
from repody_core.schemas.approvals import CreateApprovalRequest

_DATA = {
    "invoice": {"total": "120.00", "line_items": [{"amount": "100.00"}, {"amount": "20.00"}]},
    "tags": ["a", "b"],
}


def _data() -> dict[str, Any]:
    return deepcopy(_DATA)


def test_a_nested_field_is_replaced() -> None:
    data = _data()
    before = apply_field_override(data, "invoice.total", "125.00")
    assert (before, data["invoice"]["total"]) == ("120.00", "125.00")


@pytest.mark.parametrize("path", ["idp_report_ids", "idp_report_ids.0", "fraud_analysis_id"])
def test_a_correction_cannot_swap_review_evidence(path: str) -> None:
    snapshot = {"idp_report_ids": ["report"], "fraud_analysis_id": "analysis"}
    with pytest.raises(InvalidInputError, match="evidence"):
        apply_field_override(snapshot, path, "unrelated")
    assert snapshot == {"idp_report_ids": ["report"], "fraud_analysis_id": "analysis"}


@pytest.mark.parametrize("key", ["idp_report_ids", "fraud_analysis_id"])
def test_manual_review_cannot_claim_pipeline_evidence(key: str) -> None:
    with pytest.raises(ValidationError, match="evidence"):
        CreateApprovalRequest(case_id="case", stage_name="manual", payload_snapshot={key: "old"})


def test_an_item_inside_a_list_is_replaced_and_the_list_kept() -> None:
    data = _data()
    before = apply_field_override(data, "invoice.line_items.1.amount", "25.00")
    assert before == "20.00"
    assert data["invoice"]["line_items"] == [{"amount": "100.00"}, {"amount": "25.00"}]
    before = apply_field_override(data, "tags.0", "z")
    assert (before, data["tags"]) == ("a", ["z", "b"])


def test_a_field_the_extraction_missed_can_be_added() -> None:
    data = _data()
    before = apply_field_override(data, "invoice.currency", "EUR")
    assert (before, data["invoice"]["currency"]) == (None, "EUR")


def test_a_grouped_field_is_replaced_under_its_dotted_key() -> None:
    """The extraction reports ``seller.id`` as one key, not as an object."""
    fields = {"seller.id": "A1", "seller.rows": [{"tax.rate": 20}], "total": 5}
    data = {"extracted_data": {"invoice_1": fields}}
    assert apply_field_override(data, "extracted_data.invoice_1.seller.id", "B2") == "A1"
    path = "extracted_data.invoice_1.seller.rows.0.tax.rate"
    assert apply_field_override(data, path, 10) == 20
    assert fields == {"seller.id": "B2", "seller.rows": [{"tax.rate": 10}], "total": 5}
    with pytest.raises(InvalidInputError, match="does not exist"):
        apply_field_override(data, "extracted_data.invoice_1.seller.name", "x")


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
        apply_field_override(_data(), path, "x")
    assert raised.value.status_code == 422
