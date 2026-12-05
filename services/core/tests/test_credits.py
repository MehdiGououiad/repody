"""Core owns credit grants and records each native extraction debit once."""

import asyncio

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.contracts import CaseRef
from repody_common.ids import new_id
from repody_core.api.deps import optional_user
from repody_core.app.ports import CoreStore
from repody_core.infra.auth import CoreUser
from repody_core.infra.models import PipelineRun
from repody_core.main import create_app
from repody_core.schemas.cases import CreateCaseRequest
from repody_core.schemas.errors import ConflictError
from repody_core.schemas.pipelines import PipelineStageRecord, PipelineTaskInput
from repody_core.worker import record_pipeline_stage_result


async def test_credit_grants_are_idempotent_audited_and_tenant_scoped(
    core_store: CoreStore,
) -> None:
    app = create_app()
    current: CoreUser | None = None
    app.dependency_overrides[optional_user] = lambda: current
    payload = {"account_id": "client-atlas", "amount": 40, "note": "Test grant"}
    headers = {"Idempotency-Key": "atlas-grant"}
    path = "/v1/credits/grants"
    usage_path = "/v1/credits/usage"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(usage_path)).status_code == 401
        current = CoreUser("atlas-operator", frozenset({"operator"}), client="client-atlas")
        assert (await client.post(path, json=payload, headers=headers)).status_code == 403
        assert (
            await client.get(usage_path, params={"account_id": "client-other"})
        ).status_code == 403
        assert (await client.get(usage_path)).json()["accounts"][0]["balance"] == 0
        current = CoreUser("atlas-viewer", frozenset({"viewer"}), client="client-atlas")
        assert (await client.get(usage_path)).status_code == 403

        current = CoreUser("platform-admin", frozenset({"platform_admin"}))
        assert (await client.post(path, json=payload)).status_code == 422
        assert (
            await client.post(path, json=payload, headers={"Idempotency-Key": "   "})
        ).status_code == 422
        assert (
            await client.post(path, json=payload | {"amount": 0}, headers=headers)
        ).status_code == 422
        first, retry = await asyncio.gather(
            client.post(path, json=payload, headers=headers),
            client.post(path, json=payload, headers=headers),
        )
        assert first.status_code == retry.status_code == 201
        grant = first.json()
        assert grant == retry.json()
        assert grant["actor_sub"] == "platform-admin"
        assert "request_key" not in grant
        assert (
            await client.post(path, json=payload | {"amount": 41}, headers=headers)
        ).status_code == 409
        assert (
            await client.post(path, json=payload | {"account_id": "client-other"}, headers=headers)
        ).status_code == 201
        assert len((await client.get(usage_path)).json()["accounts"]) == 2

        current = CoreUser("atlas-admin", frozenset({"admin"}), client="client-atlas")
        [total] = (await client.get(usage_path)).json()["accounts"]
        assert total == {
            "account_id": "client-atlas",
            "credits_granted": 40,
            "balance": 40,
            "pages_charged": 0,
            "extraction_stages": 0,
        }
        audit = await core_store.list_audit_events(account_id="client-atlas")
        [event] = audit
        assert event.action == "credits.granted"
        assert event.resource_id == grant["id"]
        assert event.detail == {"amount": 40, "note": "Test grant"}


async def test_credit_debit_is_atomic_with_a_native_stage_and_survives_retention(
    core_store: CoreStore, db_session: AsyncSession
) -> None:
    account = "client-atlas"
    case_id = new_id("case")
    pipeline_id = new_id("pipe")
    await core_store.create_case(
        case_id=case_id,
        actor_sub="maker",
        request=CreateCaseRequest(account_id=account),
    )
    await core_store.create_pipeline_run(
        pipeline_id=pipeline_id,
        case_id=case_id,
        stages=[],
        actor_sub="maker",
        account_id=account,
        dispatch_input=PipelineTaskInput(case=CaseRef(case_id=case_id, account_id=account)),
    )
    extraction = PipelineStageRecord(
        pipeline_id=pipeline_id,
        case_id=case_id,
        account_id=account,
        stage_index=0,
        stage_kind="published_idp_workflow",
        status="failed",  # A rule can reject the result after the model did its work.
        metered_pages=3,
    )
    with pytest.raises(ConflictError):
        await record_pipeline_stage_result(
            extraction.model_copy(update={"account_id": "other"}), None
        )
    await asyncio.gather(
        record_pipeline_stage_result(extraction, None),
        record_pipeline_stage_result(extraction, None),
    )
    await record_pipeline_stage_result(extraction.model_copy(update={"metered_pages": 9}), None)
    await record_pipeline_stage_result(
        extraction.model_copy(update={"stage_kind": "idp", "stage_index": 1}), None
    )
    await record_pipeline_stage_result(
        extraction.model_copy(update={"stage_kind": "fraud_post_verify", "stage_index": 2}), None
    )
    # An older durable receipt can replay after upgrade without historical charging.
    old = extraction.model_dump(exclude={"metered_pages"})
    await record_pipeline_stage_result(
        PipelineStageRecord.model_validate(old | {"stage_index": 3}), None
    )
    await core_store.set_pipeline_status(pipeline_id, "rejected")
    with pytest.raises(ConflictError):
        await record_pipeline_stage_result(extraction.model_copy(update={"stage_index": 4}), None)

    [usage] = await core_store.list_credit_usage(
        account_id=account, include_all=False, limit=25, offset=0
    )
    assert (usage.balance, usage.pages_charged, usage.extraction_stages) == (-3, 3, 1)
    [deployment] = await core_store.list_credit_usage(
        account_id=None, include_all=False, limit=25, offset=0
    )
    assert deployment.account_id is None
    assert deployment.pages_charged == 0

    await db_session.execute(delete(PipelineRun).where(PipelineRun.id == pipeline_id))
    await db_session.commit()
    assert await core_store.list_credit_usage(
        account_id=account, include_all=False, limit=25, offset=0
    ) == [usage]
