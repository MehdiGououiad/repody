"""A correction is held to its document's template, and the rules run again on it."""

from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient, Response

from repody_common.contracts import CaseRef
from repody_core.api.deps import get_publisher, get_store
from repody_core.app.corrections import read_correction
from repody_core.domain.errors import InvalidCorrectionError
from repody_core.main import create_app
from repody_core.schemas.pipelines import (
    FraudPreCheckStage,
    IdpDocumentsStage,
    PipelineApprovalRequest,
    PipelineTaskInput,
)
from repody_core.worker import read_pipeline_approval

ACCOUNT = "client-a"
TOTAL = "extracted_data.invoice_1.total"
_FIELDS = [
    {"name": "total", "templateType": "number"},
    {"name": "subtotal", "templateType": "number"},
    {"name": "vat", "templateType": "number"},
    {"name": "pages", "templateType": "integer"},
    {"name": "date", "templateType": "date"},
    {"name": "paid", "templateType": "boolean"},
    {"name": "number", "templateType": "verbatim-string"},
    {"name": "kind", "templateType": "enum", "enumValues": ["goods", "services"]},
    {"name": "codes", "templateType": "number-list"},
    {
        "name": "seller",
        "templateType": "object",
        "children": [{"name": "id", "templateType": "verbatim-string"}],
    },
    {
        "name": "lines",
        "templateType": "object-array",
        "children": [
            {"name": "label", "templateType": "verbatim-string"},
            {"name": "amount", "templateType": "number"},
        ],
    },
]
_TOTAL_RULE = {
    "id": "r1",
    "name": "Total",
    "conditions": [
        {
            "left": {"kind": "field", "field": "total"},
            "operator": "==",
            "right": {
                "kind": "arithmetic",
                "op": "+",
                "left": {"kind": "field", "field": "subtotal"},
                "right": {"kind": "field", "field": "vat"},
            },
        }
    ],
}


def _stage(locale: str | None = None) -> IdpDocumentsStage:
    template = {"id": "t1", "documentType": "Invoice", "schema": _FIELDS}
    return IdpDocumentsStage.model_validate(
        {
            "documents": [{"artifact_id": "a1", "template": template}],
            "rules": [_TOTAL_RULE],
            "locale": locale,
        }
    )


@pytest.mark.parametrize(
    ("field", "typed", "stored"),
    [
        ("total", 12.5, 12.5),
        ("total", "1250.50", 1250.5),
        ("total", "1 250,50", 1250.5),
        ("total", "", None),
        ("pages", "3", 3),
        ("date", "2026-12-31", "2026-12-31"),
        ("date", "31/12/2026", "2026-12-31"),
        ("paid", "true", True),
        ("number", " F-01 ", "F-01"),
        ("kind", "goods", "goods"),
        ("codes", [1, "2,5"], [1, 2.5]),
        ("codes.0", "7", 7),
        ("seller.id", "X1", "X1"),
        ("lines", [{"label": "a", "amount": "1,5"}], [{"label": "a", "amount": 1.5}]),
        ("lines.0.amount", "9", 9),
        ("lines.0", {"amount": 2}, {"amount": 2}),
    ],
)
def test_a_correction_is_stored_as_the_extraction_would(
    field: str, typed: Any, stored: Any
) -> None:
    found = read_correction(_stage("fr-MA"), f"extracted_data.invoice_1.{field}", typed)
    assert (found, type(found)) == (stored, type(stored))


@pytest.mark.parametrize(
    ("field", "typed"),
    [
        ("total", "abc"),
        ("total", True),
        ("total", float("inf")),
        ("total", [1]),
        ("pages", 2.5),
        ("date", "32/13/2026"),
        ("date", 20261231),
        ("paid", "maybe"),
        ("number", {"a": 1}),
        ("kind", "other"),
        ("codes", ["x"]),
        ("lines", "gone"),
        ("lines", ["gone"]),
        ("lines", [{"price": 1}]),
        ("lines.0.amount", "gone"),
        ("lines.first.amount", 1),
        ("seller", {"id": "X1"}),
        ("totl", 5),
        ("total.cents", 5),
    ],
)
def test_a_value_of_another_type_or_an_unknown_field_is_refused(field: str, typed: Any) -> None:
    with pytest.raises(InvalidCorrectionError):
        read_correction(_stage("fr-MA"), f"extracted_data.invoice_1.{field}", typed)


def test_a_number_the_country_and_the_screen_read_differently_is_refused() -> None:
    german = _stage("de-DE")
    with pytest.raises(InvalidCorrectionError):
        read_correction(german, TOTAL, "1.235")
    assert read_correction(german, TOTAL, "1,235") == 1.235
    assert read_correction(german, TOTAL, "1235") == 1235


@pytest.mark.parametrize("path", ["extracted_data", "extracted_data.invoice_1",
                                  "extracted_data.invoice_2.total"])  # fmt: skip
def test_a_whole_document_or_another_one_cannot_be_replaced(path: str) -> None:
    with pytest.raises(InvalidCorrectionError):
        read_correction(_stage(), path, {"total": 1})


class _Review:
    def __init__(self, client: AsyncClient, approval_id: str) -> None:
        self._client, self._url = client, f"/v1/approvals/{approval_id}"

    async def post(self, step: str, user: str, body: dict[str, Any]) -> Response:
        headers = {"X-Dev-User": user}
        return await self._client.post(f"{self._url}/{step}", headers=headers, json=body)

    async def make(self, value: Any = None, step: str = "make") -> Response:
        item = {"field_path": TOTAL, "after_value": value, "reason": "misread"}
        return await self.post(step, "maker", {"overrides": [] if value is None else [item]})

    async def decide(self, decision: str, note: str = "") -> Response:
        return await self.post("check", "checker", {"decision": decision, "note": note})


@pytest.fixture
async def client(core_store: Any, core_gateway: Any) -> Any:
    app = create_app()
    app.dependency_overrides[get_store] = lambda: core_store
    app.dependency_overrides[get_publisher] = lambda: core_gateway
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as found:
        yield found


async def _open_review(store: Any, client: AsyncClient, fields: dict[str, Any]) -> _Review:
    case = (await client.post("/v1/cases", json={"external_ref": "INV-1"})).json()
    stages = [FraudPreCheckStage(), _stage()]
    run_id = "pipe-corrections"
    await store.create_pipeline_run(
        pipeline_id=run_id,
        case_id=case["id"],
        stages=[stage.model_dump(mode="json") for stage in stages],
        actor_sub="maker",
        account_id=case["account_id"],
        dispatch_input=PipelineTaskInput(
            pipeline_run_id=run_id,
            case=CaseRef(case_id=case["id"], account_id=case["account_id"]),
            stages=stages,
        ),
    )
    await store.set_pipeline_status(run_id, "running")
    request = PipelineApprovalRequest(
        approval_id=f"{run_id}:review:1",
        case_id=case["id"],
        account_id=case["account_id"],
        stage_name="idp_review",
        initial_payload={"extracted_data": {"invoice_1": fields}},
    )
    state = await read_pipeline_approval(request, None)  # pyright: ignore[reportArgumentType]
    assert state.status == "waiting_maker"
    return _Review(client, request.approval_id)


async def test_a_total_cannot_become_a_word(core_store: Any, client: AsyncClient) -> None:
    review = await _open_review(core_store, client, {"total": 120, "subtotal": 100, "vat": 20})
    refused = await review.make("abc")
    assert refused.status_code == 422
    assert refused.json()["code"] == "correction_type"
    assert refused.json()["params"] == {"field": TOTAL, "type": "number"}


async def test_the_rules_run_again_and_a_broken_one_needs_a_reason(
    core_store: Any, client: AsyncClient
) -> None:
    review = await _open_review(core_store, client, {"total": 120, "subtotal": 100, "vat": 20})

    preview = await review.make(500, step="preview")
    assert [rule["status"] for rule in preview.json()["rule_results"]] == ["failed"]

    made = (await review.make(500)).json()
    assert [rule["status"] for rule in made["rule_results"]] == ["failed"]
    silent = await review.decide("approved")
    assert (silent.status_code, silent.json()["code"]) == (422, "approval_note_required")
    assert (await review.decide("approved", "Agreed by phone")).json()["status"] == "approved"

    events = await core_store.list_audit_events(account_id=None)
    detail = next(e.detail for e in events if e.action == "approval.checker_decided")
    assert detail["rule_counts"] == {"failed": 1}
    assert len(detail["rules_sha256"]) == 64


async def test_a_correction_that_repairs_a_rule_is_approved_without_a_note(
    core_store: Any, client: AsyncClient
) -> None:
    review = await _open_review(core_store, client, {"total": 12, "subtotal": 100, "vat": 20})
    made = (await review.make("120.00")).json()
    assert made["payload_snapshot"]["extracted_data"]["invoice_1"]["total"] == 120
    assert [rule["status"] for rule in made["rule_results"]] == ["passed"]
    assert (await review.decide("approved")).status_code == 200


@pytest.mark.parametrize("decision", ["rejected", "returned_to_maker"])
async def test_turning_a_review_down_needs_a_reason(
    core_store: Any, client: AsyncClient, decision: str
) -> None:
    review = await _open_review(core_store, client, {"total": 120, "subtotal": 100, "vat": 20})
    await review.make()
    refused = await review.decide(decision, "  ")
    assert refused.json()["code"] == "approval_note_required"
    assert (await review.decide(decision, "Wrong supplier")).status_code == 200
