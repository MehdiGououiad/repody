"""Core owns credit grants and records each native extraction debit once."""

import asyncio
import json
from collections.abc import Callable
from io import BytesIO
from typing import Any
from unittest.mock import MagicMock

import pytest
from hatchet_sdk import Context, NonRetryableError
from httpx import ASGITransport, AsyncClient
from pypdf import PdfWriter
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.contracts import CaseRef
from repody_common.entitlements import ModuleId
from repody_common.ids import new_id
from repody_common.ports import EntitlementProvider
from repody_core.api.deps import (
    get_case_storage,
    get_dispatcher,
    get_entitlement_provider,
    optional_user,
)
from repody_core.app.page_count import count_pages
from repody_core.app.ports import CoreStore, PipelineDispatcher
from repody_core.domain.errors import CoreError
from repody_core.infra.auth import CoreUser
from repody_core.infra.models import PipelineRun
from repody_core.main import create_app
from repody_core.schemas.cases import ArtifactCreate, CreateCaseRequest
from repody_core.schemas.credits import CreditGrantRequest
from repody_core.schemas.pipelines import (
    ExtractionCreditStart,
    PipelineStageRecord,
    PipelineTaskInput,
)
from repody_core.settings import get_settings
from repody_core.worker import begin_extraction_credit, record_pipeline_stage_result

TASK_CONTEXT = MagicMock(spec=Context)  # the tasks under test never read it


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
            "held": 0,
            "available": 40,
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
        dispatch_input=PipelineTaskInput(
            pipeline_run_id=pipeline_id, case=CaseRef(case_id=case_id, account_id=account)
        ),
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
    with pytest.raises(NonRetryableError):
        await record_pipeline_stage_result(
            extraction.model_copy(update={"account_id": "other"}), TASK_CONTEXT
        )
    await asyncio.gather(
        record_pipeline_stage_result(extraction, TASK_CONTEXT),
        record_pipeline_stage_result(extraction, TASK_CONTEXT),
    )
    await record_pipeline_stage_result(
        extraction.model_copy(update={"metered_pages": 9}), TASK_CONTEXT
    )
    await record_pipeline_stage_result(
        extraction.model_copy(update={"stage_kind": "idp", "stage_index": 1}), TASK_CONTEXT
    )
    await record_pipeline_stage_result(
        extraction.model_copy(update={"stage_kind": "fraud_post_verify", "stage_index": 2}),
        TASK_CONTEXT,
    )
    await core_store.set_pipeline_status(pipeline_id, "rejected")
    with pytest.raises(NonRetryableError):
        await record_pipeline_stage_result(
            extraction.model_copy(update={"stage_index": 4}), TASK_CONTEXT
        )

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


async def test_credit_admission_serializes_and_settles_using_the_pipeline_lifecycle(
    core_store: CoreStore,
    core_gateway: PipelineDispatcher,
    entitlement_factory: Callable[[tuple[ModuleId, ...]], EntitlementProvider],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "credits_enforced", True)
    monkeypatch.setattr(settings, "credit_page_limit", 2)
    app = create_app()
    app.dependency_overrides[get_dispatcher] = lambda: core_gateway
    app.dependency_overrides[get_entitlement_provider] = lambda: entitlement_factory(("idp",))
    account = "client-credit-test"
    case = await core_store.create_case(
        case_id=new_id("case"),
        actor_sub="maker",
        request=CreateCaseRequest(
            account_id=account,
            artifacts=[
                ArtifactCreate(
                    storage_key="invoice.pdf",
                    sha256="a" * 64,
                    mime_type="application/pdf",
                    byte_size=100,
                )
            ],
        ),
    )
    stages = {
        "stages": [
            {
                "kind": "idp_documents",
                "documents": [
                    {
                        "artifact_id": case.artifacts[0].id,
                        "template": {"id": "invoice", "markdownExtraction": True},
                    }
                ],
            }
        ],
    }
    other_case = await core_store.create_case(
        case_id=new_id("case"),
        actor_sub="maker",
        request=CreateCaseRequest(
            account_id=account,
            artifacts=[
                ArtifactCreate(
                    storage_key="invoice-2.pdf",
                    sha256="b" * 64,
                    mime_type="application/pdf",
                    byte_size=100,
                )
            ],
        ),
    )
    other_stages = {
        "stages": [
            {
                "kind": "idp_documents",
                "documents": [
                    {
                        "artifact_id": other_case.artifacts[0].id,
                        "template": {"id": "invoice", "markdownExtraction": True},
                    }
                ],
            }
        ],
    }
    submit = f"/v1/cases/{case.id}/pipelines"
    other_submit = f"/v1/cases/{other_case.id}/pipelines"
    grant = {"account_id": account, "amount": 2, "note": "Admission test"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:

        async def wallet() -> tuple[int, int, int]:
            response = await client.get("/v1/credits/usage", params={"account_id": account})
            [usage] = response.json()["accounts"]
            return usage["balance"], usage["held"], usage["available"]

        assert (await client.post(submit, json=stages)).status_code == 402
        assert not (await client.get(submit)).json()
        assert (
            await client.post(
                "/v1/credits/grants", json=grant, headers={"Idempotency-Key": "first"}
            )
        ).status_code == 201
        replies = await asyncio.gather(
            client.post(submit, json=stages), client.post(other_submit, json=other_stages)
        )
        assert sorted(response.status_code for response in replies) == [202, 402]
        (admitted,) = [response.json() for response in replies if response.status_code == 202]
        empty = ExtractionCreditStart(pipeline_id=admitted["id"], account_id=account, stage_index=0)
        assert await wallet() == (2, 2, 0)
        assert (await client.post(f"/v1/pipelines/{admitted['id']}/cancel")).status_code == 200
        assert not (await begin_extraction_credit(empty, TASK_CONTEXT)).accepted
        assert await wallet() == (2, 0, 2)

        failed_dispatch = new_id("pipe")
        await core_store.create_pipeline_run(
            pipeline_id=failed_dispatch,
            case_id=case.id,
            stages=[],
            actor_sub="maker",
            account_id=account,
            credit_holds={0: 2},
            dispatch_input=PipelineTaskInput(
                pipeline_run_id=failed_dispatch, case=CaseRef(case_id=case.id, account_id=account)
            ),
        )
        assert await wallet() == (2, 2, 0)
        assert await core_store.record_dispatch_failure(failed_dispatch, max_attempts=1) == 1
        assert await wallet() == (2, 0, 2)

        interrupted = (await client.post(submit, json=stages)).json()["id"]
        started = ExtractionCreditStart(pipeline_id=interrupted, account_id=account, stage_index=0)
        assert (await begin_extraction_credit(started, TASK_CONTEXT)).accepted
        cancel_path = f"/v1/pipelines/{interrupted}/cancel"
        assert (await client.post(cancel_path)).status_code == 200
        assert (await client.post(cancel_path)).status_code == 200
        # Starting a stage is not a page receipt. Repeated cancellation releases it once.
        assert await wallet() == (2, 0, 2)

        completed = (await client.post(submit, json=stages)).json()["id"]
        assert (
            await begin_extraction_credit(
                ExtractionCreditStart(pipeline_id=completed, account_id=account, stage_index=0),
                TASK_CONTEXT,
            )
        ).accepted
        report = PipelineStageRecord(
            pipeline_id=completed,
            case_id=case.id,
            account_id=account,
            stage_index=0,
            stage_kind="idp_documents",
            metered_pages=1,
        )
        with pytest.raises(NonRetryableError, match="credit reservation"):
            await record_pipeline_stage_result(
                report.model_copy(update={"metered_pages": 3}), TASK_CONTEXT
            )
        assert await wallet() == (2, 2, 0)
        await record_pipeline_stage_result(report, TASK_CONTEXT)
        await record_pipeline_stage_result(report, TASK_CONTEXT)
        assert await wallet() == (1, 0, 1)
        await core_store.set_pipeline_status(completed, "done")
        assert await wallet() == (1, 0, 1)
        await core_store.delete_case(case.id, account=account, actor_sub="admin")
        assert await wallet() == (1, 0, 1)


@pytest.mark.parametrize("pages", [0, 3])
async def test_refused_stage_charges_only_read_pages_once(
    core_store: CoreStore, pages: int
) -> None:
    account = "client-refused"
    await core_store.grant_credits(
        CreditGrantRequest(account_id=account, amount=30, note="Refusal test"),
        request_key="refusal",
        actor_sub="platform-admin",
    )
    case_id = new_id("case")
    pipeline_id = new_id("pipe")
    await core_store.create_case(
        case_id=case_id, actor_sub="maker", request=CreateCaseRequest(account_id=account)
    )
    await core_store.create_pipeline_run(
        pipeline_id=pipeline_id,
        case_id=case_id,
        stages=[],
        actor_sub="maker",
        account_id=account,
        credit_holds={0: 30},
        dispatch_input=PipelineTaskInput(
            pipeline_run_id=pipeline_id, case=CaseRef(case_id=case_id, account_id=account)
        ),
    )
    started = ExtractionCreditStart(pipeline_id=pipeline_id, account_id=account, stage_index=0)
    assert (await begin_extraction_credit(started, TASK_CONTEXT)).accepted
    record = PipelineStageRecord(
        pipeline_id=pipeline_id,
        case_id=case_id,
        account_id=account,
        stage_index=0,
        stage_kind="idp_documents",
        status="failed",
        output={"error": "The PDF requires a password to open.", "pages_processed": pages},
        metered_pages=pages,
    )
    await record_pipeline_stage_result(record, TASK_CONTEXT)
    await record_pipeline_stage_result(record, TASK_CONTEXT)
    await core_store.set_pipeline_status(
        pipeline_id, "failed", error="The PDF requires a password to open."
    )

    [usage] = await core_store.list_credit_usage(
        account_id=account, include_all=False, limit=25, offset=0
    )
    assert (usage.balance, usage.held, usage.pages_charged) == (30 - pages, 0, pages)


def _pdf(pages: int) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def test_pages_are_counted_at_upload_and_a_locked_pdf_is_refused() -> None:
    assert count_pages(_pdf(3), "application/pdf") == 3
    assert count_pages(b"\xff\xd8\xff", "image/jpeg") == 1
    assert count_pages(b"%PDF-1.7 damaged", "application/pdf") is None
    locked = PdfWriter(clone_from=BytesIO(_pdf(2)))
    locked.encrypt("secret", algorithm="RC4-128")
    output = BytesIO()
    locked.write(output)
    with pytest.raises(CoreError) as refused:
        count_pages(output.getvalue(), "application/pdf", "bail.pdf")
    assert (refused.value.code, refused.value.params) == ("file_locked", {"name": "bail.pdf"})


async def test_a_run_holds_the_pages_of_its_documents_up_to_the_limit(
    core_store: CoreStore,
    core_gateway: Any,
    core_storage: Any,
    entitlement_factory: Callable[[tuple[ModuleId, ...]], EntitlementProvider],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "credits_enforced", True)
    monkeypatch.setattr(settings, "credit_page_limit", 5)
    account = "client-fair-credits"
    await core_store.grant_credits(
        CreditGrantRequest(account_id=account, amount=12, note="test"),
        request_key="grant-fair",
        actor_sub="platform-admin",
    )
    app = create_app()
    app.dependency_overrides[optional_user] = lambda: CoreUser(
        "maker", frozenset({"operator"}), client=account
    )
    app.dependency_overrides[get_dispatcher] = lambda: core_gateway
    app.dependency_overrides[get_entitlement_provider] = lambda: entitlement_factory(("idp",))
    app.dependency_overrides[get_case_storage] = lambda: core_storage
    files = {"short": _pdf(1), "long": _pdf(9), "damaged": b"%PDF-1.7 damaged"}
    template = {"markdownExtraction": True}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        reply = await client.post(
            "/v1/pipelines",
            headers={"Idempotency-Key": "fair-credits"},
            data={
                "launch": json.dumps(
                    {
                        "stages": [
                            {
                                "kind": "idp_draft",
                                "documents": [{"id": name} | template for name in files],
                            }
                        ]
                    }
                )
            },
            files=[("files", (f"{n}.pdf", data, "application/pdf")) for n, data in files.items()],
        )
        assert reply.status_code == 202, reply.text
        [usage] = (await client.get("/v1/credits/usage")).json()["accounts"]
    # One page, nine pages cut at the limit, and the limit when the count is unknown.
    assert usage["held"] == 1 + 5 + 5
    [task_input] = core_gateway.dispatched
    assert sorted(task_input.idp_document_page_limits.values()) == [1, 5, 5]
    assert {a.artifact_id for a in task_input.case.artifacts} == set(
        task_input.idp_document_page_limits
    )
