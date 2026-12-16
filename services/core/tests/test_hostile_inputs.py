"""Inputs no form sends: Core refuses them with a 422, never a 500."""

import json
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from repody_core.api.deps import get_case_storage, get_dispatcher, get_entitlement_provider
from repody_core.main import create_app


@pytest.fixture
def nested() -> Any:
    value: Any = 1
    for _ in range(3000):
        value = [value]
    return value


@pytest.mark.usefixtures("core_store")
async def test_text_postgres_cannot_store_and_values_nested_too_deeply(
    entitlement_factory: Any, core_storage: Any, core_gateway: Any, nested: Any
) -> None:
    app = create_app()
    app.dependency_overrides[get_entitlement_provider] = lambda: entitlement_factory(("fraud",))
    app.dependency_overrides[get_case_storage] = lambda: core_storage
    app.dependency_overrides[get_dispatcher] = lambda: core_gateway
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        case = (await client.post("/v1/cases", json={"external_ref": "A-1"})).json()
        override = {"field_path": "total", "after_value": nested, "reason": "misread"}
        answers = [
            await client.get("/v1/cases/abc%00def"),
            await client.get("/v1/cases", params={"q": "a\0b"}),
            await client.post("/v1/cases", json={"external_ref": "a\0b"}),
            await client.post("/v1/cases", json={"input_payload": {"text": "a\0b"}}),
            await client.post("/v1/cases", json={"input_payload": {"a": nested}}),
            await client.post(
                "/v1/approvals",
                json={"case_id": case["id"], "stage_name": "x", "payload_snapshot": {"a": nested}},
            ),
            await client.post("/v1/approvals/apr-1/make", json={"overrides": [override]}),
            await client.post(
                "/v1/fraud/scans",
                data={"document_type": "invoice", "extracted_data": json.dumps({"a": nested})},
                files={"files": ("a.pdf", b"%PDF-1.4", "application/pdf")},
            ),
        ]
        assert [answer.status_code for answer in answers] == [422] * len(answers)
        assert (await client.get("/v1/cases")).json()["total"] == 1
