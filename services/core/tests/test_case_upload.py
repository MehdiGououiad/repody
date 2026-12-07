"""Exercise FastAPI's multipart limits on the case upload entry point."""

from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from repody_core.api.cases import MAX_MULTIPART_BODY_BYTES
from repody_core.api.deps import (
    get_case_storage,
    get_dispatcher,
    get_entitlement_provider,
    get_store,
    optional_user,
)
from repody_core.infra.auth import CoreUser
from repody_core.main import create_app
from repody_core.schemas.cases import CreateCaseRequest
from repody_core.schemas.pipelines import StartPipelineRequest


async def test_case_upload_rejects_oversized_body_before_storage(core_store: Any) -> None:
    app = create_app()
    app.dependency_overrides[get_store] = lambda: core_store

    def storage_not_reached():
        raise AssertionError("An oversized multipart request must stop before storage")

    app.dependency_overrides[get_case_storage] = storage_not_reached
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/cases/with-files",
            data={"case": "{}"},
            files={
                "files": (
                    "oversized.pdf",
                    b"0" * (MAX_MULTIPART_BODY_BYTES + 1),
                    "application/pdf",
                )
            },
        )
    assert response.status_code == 413


async def test_tenant_requires_uploaded_pipeline_sources(
    core_store: Any, core_gateway: Any, entitlement_factory: Any
) -> None:
    app = create_app()
    tenant = "client-test"
    app.dependency_overrides[get_store] = lambda: core_store
    app.dependency_overrides[get_dispatcher] = lambda: core_gateway
    app.dependency_overrides[get_entitlement_provider] = lambda: entitlement_factory(("fraud",))
    app.dependency_overrides[optional_user] = lambda: CoreUser(
        subject="operator", roles=frozenset({"operator"}), client=tenant
    )
    metadata = {
        "account_id": tenant,
        "artifacts": [
            {
                "storage_key": "legacy.pdf",
                "sha256": "0" * 64,
                "mime_type": "application/pdf",
                "byte_size": 5,
            }
        ],
    }
    legacy = await core_store.create_case(
        case_id="case-legacy",
        actor_sub="operator",
        request=CreateCaseRequest.model_validate(metadata),
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        submitted = await client.post("/v1/cases", json=metadata)
        assert submitted.status_code == 403
        started = await client.post(
            f"/v1/cases/{legacy.id}/pipelines", json={"stages": [{"kind": "fraud_pre_check"}]}
        )
        assert started.status_code == 403
    assert core_gateway.dispatched == []


async def test_single_mode_operator_cannot_attach_artifacts_or_spoof_account(
    core_store: Any, core_gateway: Any, entitlement_factory: Any
) -> None:
    """In single-tenant mode user.account is None, yet operators must not have platform_admin privileges."""
    app = create_app()
    app.dependency_overrides[get_store] = lambda: core_store
    app.dependency_overrides[get_dispatcher] = lambda: core_gateway
    app.dependency_overrides[get_entitlement_provider] = lambda: entitlement_factory(("fraud",))
    single_op = CoreUser(subject="single-op", roles=frozenset({"operator"}), client=None)
    app.dependency_overrides[optional_user] = lambda: single_op

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        denied = await client.post(
            "/v1/cases",
            json={
                "account_id": "other-bank",
                "artifacts": [
                    {
                        "storage_key": "cases/victim/secret.pdf",
                        "sha256": "0" * 64,
                        "mime_type": "application/pdf",
                        "byte_size": 5,
                    }
                ],
            },
        )
        assert denied.status_code == 403

        spoofed = await client.post(
            "/v1/cases",
            json={"account_id": "other-bank", "external_ref": "LOCAL-1"},
        )
        assert spoofed.status_code == 201
        assert spoofed.json()["account_id"] is None


def test_a_case_payload_must_fit_in_an_agent_task() -> None:
    CreateCaseRequest(input_payload={"blob": "x" * (200 * 1024)})
    with pytest.raises(ValidationError, match="Upload large data as an artifact"):
        CreateCaseRequest(input_payload={"blob": "x" * (300 * 1024)})


def test_a_pipeline_has_at_most_twenty_stages() -> None:
    StartPipelineRequest.model_validate({"stages": [{"kind": "fraud_scan"}] * 20})
    with pytest.raises(ValidationError):
        StartPipelineRequest.model_validate({"stages": [{"kind": "fraud_scan"}] * 21})
