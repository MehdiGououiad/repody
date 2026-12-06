"""Regression tests for PR 1A Core P0s: RLS isolation, AB-BA concurrency, Turnstile quota,
RFC 9457 errors, per-account audit chains, and non-durable IDP stage finalization."""

import asyncio
import hashlib
from collections.abc import Callable
from typing import Any

import pytest
from hatchet_sdk import NonRetryableException
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.contracts import (
    ArtifactRef,
    ExtractionMeta,
    IdpDocumentExtraction,
    IdpExtractDocumentOutput,
)
from repody_common.document_templates import DocumentDef, SchemaField
from repody_common.entitlements import ModuleId
from repody_common.ids import new_id
from repody_common.ports import EntitlementProvider
from repody_core.api import access as access_api
from repody_core.api.deps import get_dispatcher, get_entitlement_provider, optional_user
from repody_core.app.approvals import verify_stored_audit_chain
from repody_core.app.ports import CoreStore, PipelineDispatcher
from repody_core.infra import db
from repody_core.infra.auth import CoreUser
from repody_core.infra.storage import get_case_storage
from repody_core.main import create_app
from repody_core.schemas.cases import CreateCaseRequest
from repody_core.schemas.credits import CreditGrantRequest
from repody_core.schemas.pipelines import (
    FinalizeIdpStageInput,
    IdpDocumentAssignment,
    IdpDocumentsStage,
)
from repody_core.settings import get_settings
from repody_core.worker import finalize_idp_stage_task


async def test_postgres_rls_enforces_tenant_isolation_under_nobyassrls_role(
    core_store: CoreStore, db_session: AsyncSession
) -> None:
    """Verify FORCE ROW LEVEL SECURITY isolates tenants when querying as a NOBYPASSRLS role."""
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

    # Create a session-local non-superuser NOBYPASSRLS role and grant table permissions.
    await db_session.execute(
        text(
            """
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'repody_rls_probe') THEN
                    CREATE ROLE repody_rls_probe NOLOGIN NOSUPERUSER NOBYPASSRLS;
                END IF;
            END $$;
            """
        )
    )
    await db_session.execute(
        text(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO repody_rls_probe"
        )
    )
    await db_session.commit()

    async with db.get_engine().begin() as conn:
        await conn.execute(text("SET LOCAL ROLE repody_rls_probe"))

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
        "maker-1", frozenset({"operator"}), client=account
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


async def test_finalize_idp_stage_task_maps_corrupt_report_to_non_retryable(
    core_storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``core.finalize_idp_stage`` runs S3/rules outside durable tasks and flags corrupt hashes."""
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
    bad_ref = ArtifactRef(
        artifact_id="rep-bad",
        module="idp",
        kind="json_report",
        storage_key="idp/report.json",
        bucket=core_storage.bucket,
        sha256="0" * 64,  # wrong hash!
        mime_type="application/json",
        byte_size=len(raw),
        source_artifact_id="art-src",
    )
    payload = FinalizeIdpStageInput(
        pipeline_id="",
        case_id="case-1",
        stage_index=0,
        stage=IdpDocumentsStage(
            documents=[IdpDocumentAssignment(artifact_id="art-src", template=template)]
        ),
        extraction_results=[
            IdpExtractDocumentOutput(report=bad_ref, pages_processed=1, requires_review=False)
        ],
        carry_fields=True,
    )
    with pytest.raises(NonRetryableException, match="does not match"):
        await finalize_idp_stage_task(payload, None)

    good_ref = bad_ref.model_copy(update={"sha256": hashlib.sha256(raw).hexdigest()})
    ok_payload = payload.model_copy(
        update={
            "extraction_results": [
                IdpExtractDocumentOutput(report=good_ref, pages_processed=1, requires_review=False)
            ]
        }
    )
    summary = await finalize_idp_stage_task(ok_payload, None)
    assert summary.status == "passed"
    assert summary.extracted_data == {"invoice_1": {"total": 42}}
