"""Regression tests for PR 1A Core P0s: RLS isolation, AB-BA concurrency, Turnstile quota,
RFC 9457 errors, per-account audit chains, and non-durable IDP stage finalization."""

import asyncio
import hashlib
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from hatchet_sdk import Context, NonRetryableError
from httpx import ASGITransport, AsyncClient
from openpyxl import load_workbook
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.contracts import (
    ArtifactRef,
    CaseRef,
    ExtractionMeta,
    IdpDocumentExtraction,
    IdpExtractDocumentOutput,
)
from repody_common.document_templates import DocumentDef, SchemaField
from repody_common.entitlements import ModuleId
from repody_common.ids import new_id
from repody_common.ports import EntitlementProvider
from repody_core.api import access as access_api
from repody_core.api.deps import (
    get_case_storage,
    get_dispatcher,
    get_entitlement_provider,
    optional_user,
)
from repody_core.app.approvals import (
    create_approval,
    submit_checker_decision,
    submit_maker_review,
    verify_stored_audit_chain,
)
from repody_core.app.case_export import CaseSelection, write_case_export
from repody_core.app.pipelines import build_idp_stage_record
from repody_core.app.ports import CoreStore, PipelineDispatcher
from repody_core.infra import db
from repody_core.infra.auth import CoreUser
from repody_core.infra.repository import SqlCoreStore
from repody_core.main import create_app
from repody_core.schemas.approvals import (
    CheckerDecisionRequest,
    CreateApprovalRequest,
    FieldOverrideInput,
    MakerSubmitRequest,
)
from repody_core.schemas.cases import CreateCaseRequest
from repody_core.schemas.credits import CreditGrantRequest
from repody_core.schemas.pipelines import (
    FinalizeIdpStageInput,
    IdpDocumentAssignment,
    IdpDocumentsStage,
    PipelineTaskInput,
)
from repody_core.settings import get_settings
from repody_core.worker import finalize_idp_stage_task

TASK_CONTEXT = MagicMock(spec=Context)  # the tasks under test never read it


async def test_postgres_rls_enforces_tenant_isolation_for_core_role(
    core_store: CoreStore,
) -> None:
    """FORCE ROW LEVEL SECURITY isolates tenants for Core's NOBYPASSRLS role (see conftest)."""
    case_a = await core_store.create_case(
        case_id=new_id("case"),
        actor_sub="alice",
        request=CreateCaseRequest(account_id="client-alpha", external_ref="ALPHA-1"),
    )
    case_b = await core_store.create_case(
        case_id=new_id("case"),
        actor_sub="bob",
        request=CreateCaseRequest(account_id="client-beta", external_ref="BETA-1"),
    )

    async with db.get_engine().begin() as conn:
        # Unset context fails closed (0 rows visible).
        rows = (await conn.execute(text("SELECT id FROM cases"))).scalars().all()
        assert rows == []

        # Tenant Alpha sees ONLY Alpha's case & audit events.
        await conn.execute(
            text(
                "SELECT set_config('app.tenant_id', 'client-alpha', true), "
                "set_config('app.is_platform_admin', 'false', true)"
            )
        )
        alpha_cases = (await conn.execute(text("SELECT id FROM cases"))).scalars().all()
        assert alpha_cases == [case_a.id]
        alpha_audits = (
            (await conn.execute(text("SELECT DISTINCT account_id FROM audit_events")))
            .scalars()
            .all()
        )
        assert alpha_audits == ["client-alpha"]

        # Tenant Beta sees ONLY Beta's case.
        await conn.execute(text("SELECT set_config('app.tenant_id', 'client-beta', true)"))
        beta_cases = (await conn.execute(text("SELECT id FROM cases"))).scalars().all()
        assert beta_cases == [case_b.id]

        # Platform admin sees both.
        await conn.execute(text("SELECT set_config('app.is_platform_admin', 'true', true)"))
        all_cases = set((await conn.execute(text("SELECT id FROM cases"))).scalars().all())
        assert all_cases == {case_a.id, case_b.id}


async def test_per_account_audit_chains_verify_when_interleaved(core_store: CoreStore) -> None:
    """Interleaved events across accounts and platform maintain independent valid hash chains."""
    for account in ("client-alpha", "client-beta", None, "client-alpha", "client-beta", None):
        await core_store.create_case(
            case_id=new_id("case"),
            actor_sub="maker",
            request=CreateCaseRequest(account_id=account),
        )
    events = await core_store.list_audit_events(limit=50)
    assert len(events) == 6
    by_chain: dict[str, list[int]] = {}
    for event in events:
        by_chain.setdefault(event.chain_key, []).append(event.chain_seq)
    assert by_chain == {
        "client-alpha": [1, 2],
        "client-beta": [1, 2],
        "__platform__": [1, 2],
    }
    res = await verify_stored_audit_chain(core_store, batch_size=2)
    assert res.valid is True
    assert res.checked_count == 6


async def test_concurrent_workflow_submissions_with_credits_have_no_deadlock_or_orphan_s3(
    core_store: CoreStore,
    core_gateway: PipelineDispatcher,
    core_storage: Any,
    entitlement_factory: Callable[[tuple[ModuleId, ...]], EntitlementProvider],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent submissions sharing an Idempotency-Key (or distinct keys under credits)
    never AB-BA deadlock and clean up losing S3 uploads."""
    settings = get_settings()
    monkeypatch.setattr(settings, "credits_enforced", True)
    monkeypatch.setattr(settings, "credit_page_limit", 5)

    account = "client-concurrent"
    await core_store.grant_credits(
        CreditGrantRequest(account_id=account, amount=100, note="concurrency"),
        request_key="grant-concurrent",
        actor_sub="platform-admin",
    )

    app = create_app()
    app.dependency_overrides[optional_user] = lambda: CoreUser(
        "maker-1", frozenset({"operator", "admin"}), client=account
    )
    app.dependency_overrides[get_dispatcher] = lambda: core_gateway
    app.dependency_overrides[get_entitlement_provider] = lambda: entitlement_factory(("idp",))
    app.dependency_overrides[get_case_storage] = lambda: core_storage

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        wf_res = await client.post(
            "/v1/workflows",
            json={
                "name": "Concurrent WF",
                "definition": {
                    "documents": [
                        {
                            "id": "inv",
                            "documentType": "Invoice",
                            "schema": [{"name": "total", "templateType": "number"}],
                        }
                    ]
                },
            },
        )
        assert wf_res.status_code == 201, wf_res.text
        wf_id = wf_res.json()["id"]
        pub_res = await client.post(f"/v1/workflows/{wf_id}/publish", json={"expected_revision": 1})
        assert pub_res.status_code == 200

        pdf = b"%PDF-1.7\n1 0 obj <<>> endobj\n%%EOF\n"
        # 4 concurrent duplicate idempotency-key requests + 2 distinct requests in parallel!
        tasks = [
            client.post(
                f"/v1/workflows/{wf_id}/runs",
                headers={"Idempotency-Key": "same-key"},
                data={"documents": ["inv"]},
                files=[("files", ("doc.pdf", pdf, "application/pdf"))],
            )
            for _ in range(4)
        ] + [
            client.post(
                f"/v1/workflows/{wf_id}/runs",
                headers={"Idempotency-Key": f"unique-{idx}"},
                data={"documents": ["inv"]},
                files=[("files", ("doc.pdf", pdf, "application/pdf"))],
            )
            for idx in range(2)
        ]
        responses = await asyncio.gather(*tasks)
        assert all(r.status_code == 202 for r in responses), [
            (r.status_code, r.text) for r in responses
        ]
        dup_ids = {r.json()["id"] for r in responses[:4]}
        assert len(dup_ids) == 1
        all_ids = {r.json()["id"] for r in responses}
        assert len(all_ids) == 3
        # Exactly 3 winning S3 objects remain; any losing duplicate uploads were deleted.
        assert len(core_storage.objects) == 3


async def test_access_request_rate_limit_runs_before_turnstile_and_problem_json_and_catalog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rate limit blocks 429 before calling Cloudflare Turnstile; CoreError returns RFC 9457."""
    settings = get_settings()
    monkeypatch.setattr(settings, "access_requests_enabled", True)
    monkeypatch.setattr(settings, "access_requests_per_hour", 1)
    monkeypatch.setattr(settings, "access_request_turnstile_secret", SecretStr("secret-fixture"))

    turnstile_calls = 0

    async def fake_verify(*_args: Any, **_kwargs: Any) -> bool:
        nonlocal turnstile_calls
        turnstile_calls += 1
        return True

    monkeypatch.setattr(access_api, "verify", fake_verify)
    app = create_app()
    body = {
        "name": "Ada",
        "email": "ada@example.test",
        "company": "Analytical",
        "consent": True,
        "turnstileToken": "tok-1",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post(
            "/v1/access-requests", json=body, headers={"X-Request-ID": "req-probe-42"}
        )
        assert first.status_code == 202
        assert first.headers["x-request-id"] == "req-probe-42"
        assert turnstile_calls == 1

        # Second request exceeds quota -> 429 BEFORE calling Turnstile!
        second = await client.post("/v1/access-requests", json=body)
        assert second.status_code == 429
        assert turnstile_calls == 1

        # Missing case returns RFC 9457 Problem Details while keeping `detail`.
        missing = await client.get("/v1/cases/case-does-not-exist")
        assert missing.status_code == 404
        assert missing.headers["content-type"].startswith("application/problem+json")
        problem = missing.json()
        assert problem["status"] == 404
        assert problem["title"] == "Not Found"
        assert "detail" in problem

        # Core exposes the field type catalog directly.
        cat = await client.get("/v1/catalog")
        assert cat.status_code == 200
        assert cat.json()["defaultType"] == "verbatim-string"

        # Empty upload is rejected with 422 on /v1/cases/with-files.
        empty_up = await client.post(
            "/v1/cases/with-files",
            data={"case": "{}"},
            files=[("files", ("empty.pdf", b"", "application/pdf"))],
        )
        assert empty_up.status_code == 422


@pytest.fixture
async def idp_payload(core_storage: Any, monkeypatch: pytest.MonkeyPatch) -> FinalizeIdpStageInput:
    monkeypatch.setattr("repody_core.worker.get_case_storage", lambda: core_storage)
    raw = (
        IdpDocumentExtraction(fields={"total": 42}, meta=ExtractionMeta())
        .model_dump_json()
        .encode()
    )
    await core_storage.put("idp/report.json", raw, "application/json")
    template = DocumentDef(
        id="inv",
        document_type="Invoice",
        schema=[SchemaField(name="total", template_type="number")],
    )
    report = ArtifactRef(
        artifact_id="rep-invoice",
        module="idp",
        kind="json_report",
        storage_key="idp/report.json",
        bucket=core_storage.bucket,
        sha256=hashlib.sha256(raw).hexdigest(),
        mime_type="application/json",
        byte_size=len(raw),
        source_artifact_id="art-src",
    )
    return FinalizeIdpStageInput(
        pipeline_id="pipe-1",
        case_id="case-1",
        account_id="client-atlas",
        stage_index=0,
        stage=IdpDocumentsStage(
            documents=[IdpDocumentAssignment(artifact_id="art-src", template=template)]
        ),
        extraction_results=[
            IdpExtractDocumentOutput(report=report, pages_processed=1, requires_review=False)
        ],
        carry_fields=True,
    )


async def test_finalize_idp_stage_task_maps_corrupt_report_to_non_retryable(
    core_store: SqlCoreStore,
    core_storage: Any,
    idp_payload: FinalizeIdpStageInput,
) -> None:
    await core_store.create_case(
        case_id=idp_payload.case_id,
        actor_sub="maker",
        request=CreateCaseRequest(account_id=idp_payload.account_id),
    )
    await core_storage.put("idp/report.json", b"{}", "application/json")
    with pytest.raises(NonRetryableError, match="does not match"):
        await finalize_idp_stage_task(idp_payload, TASK_CONTEXT)


async def test_idp_redelivery_returns_committed_fields_and_debit(
    core_store: SqlCoreStore,
    core_gateway: Any,
    core_storage: Any,
    idp_payload: FinalizeIdpStageInput,
    owner_session: AsyncSession,
    tmp_path: Path,
) -> None:
    payload = idp_payload
    account = payload.account_id
    await core_store.create_case(
        case_id=payload.case_id, actor_sub="maker", request=CreateCaseRequest(account_id=account)
    )
    await core_store.create_pipeline_run(
        pipeline_id=payload.pipeline_id,
        case_id=payload.case_id,
        stages=[payload.stage.model_dump(mode="json")],
        actor_sub="maker",
        account_id=account,
        dispatch_input=PipelineTaskInput(
            pipeline_run_id=payload.pipeline_id,
            case=CaseRef(case_id=payload.case_id, account_id=account),
            stages=[payload.stage],
        ),
    )
    record, _ = await build_idp_stage_record(
        payload, storage=core_storage, received_at=datetime.now(UTC)
    )
    first = await finalize_idp_stage_task(payload, TASK_CONTEXT)
    assert first.status == "passed"
    assert first.extracted_data == {"invoice_1": {"total": 42}}

    # A competing finalizer already read the report and reached a different decision.
    changed = {"status": "warning", "requires_four_eyes": True}
    assert (
        await core_store.pipelines.record_idp_stage(
            record.model_copy(update={**changed, "metered_pages": 9}),
            first.model_copy(update={**changed, "extracted_data": {"other": {}}}),
        )
        == first
    )

    # The first acknowledgement was lost. Storage is no longer available.
    core_storage.objects.clear()
    assert await finalize_idp_stage_task(payload, TASK_CONTEXT) == first
    other_case = payload.model_copy(update={"case_id": "other"})
    with pytest.raises(NonRetryableError, match="another case"):
        await finalize_idp_stage_task(other_case, TASK_CONTEXT)

    run = await core_store.get_pipeline_run(payload.pipeline_id, account=account)
    assert run is not None
    [receipt] = run.stage_results
    assert receipt.status == first.status
    assert "idp_handoff" not in receipt.model_dump()
    assert "extracted_data" not in receipt.output
    case = await core_store.get_case(payload.case_id, account=account)
    assert case is not None
    assert [item.id for item in case.artifacts] == first.generated_artifact_ids

    async def found(query: str) -> list[tuple[str, Any]]:
        cases = await core_store.list_cases(account=account, q=query)
        return [(value.field, value.value) for item in cases.items for value in item.headline]

    # The list shows what was read and finds it, then what a person corrected.
    assert await found("42") == [("total", 42)]
    review = await create_approval(
        core_store,
        actor_sub="maker",
        account_id=account,
        request=CreateApprovalRequest(
            case_id=payload.case_id,
            stage_name="review",
            payload_snapshot={"extracted_data": first.extracted_data},
        ),
    )
    await submit_maker_review(
        core_store,
        approval_id=review.id,
        maker_sub="maker",
        account_id=account,
        request=MakerSubmitRequest(
            overrides=[
                FieldOverrideInput(
                    field_path="extracted_data.invoice_1.total", after_value=57.5, reason="misread"
                )
            ]
        ),
    )
    # Maker corrections stay staged on the approval until Checker approves (CORE-09).
    assert await found("42") == [("total", 42)]
    assert await found("57,50") == []
    await submit_checker_decision(
        core_store,
        core_gateway,
        approval_id=review.id,
        checker_sub="checker",
        account_id=account,
        request=CheckerDecisionRequest(decision="approved", note="Verified against invoice"),
    )
    assert await found("42") == []
    assert await found("57,50") == [("total", 57.5)]
    selection = CaseSelection(account, q="57,50")
    assert await write_case_export(core_store, selection, tmp_path / "x.xlsx", language="fr") == 1
    titles, row = load_workbook(tmp_path / "x.xlsx")["Dossiers"].iter_rows(values_only=True)
    assert dict(zip(titles, row, strict=True))["total"] == 57.5
    [usage] = await core_store.list_credit_usage(
        account_id=account, include_all=False, limit=25, offset=0
    )
    assert (usage.pages_charged, usage.extraction_stages) == (1, 1)

    # A receipt written before the migration cannot prove the original fields.
    await owner_session.execute(
        text("UPDATE pipeline_stage_results SET idp_handoff = NULL WHERE pipeline_run_id = :id"),
        {"id": payload.pipeline_id},
    )
    await owner_session.commit()
    with pytest.raises(NonRetryableError, match="handoff is unavailable"):
        await finalize_idp_stage_task(payload, TASK_CONTEXT)
