"""Direct integration runs use the same tenant-scoped case and pipeline stores."""

import asyncio
import hashlib
import io
import json
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from hatchet_sdk import Context, NonRetryableError
from httpx import ASGITransport, AsyncClient
from pypdf import PdfReader, PdfWriter

from repody_common.contracts import (
    ArtifactRef,
    ExtractionMeta,
    IdpDocumentExtraction,
    IdpExtractDocumentOutput,
)
from repody_core.api.deps import (
    get_case_storage,
    get_dispatcher,
    get_entitlement_provider,
    optional_user,
)
from repody_core.app.ports import CoreStore
from repody_core.infra.auth import CoreUser
from repody_core.main import create_app
from repody_core.schemas.pipelines import (
    ExtractionCreditStart,
    FinalizeIdpStageInput,
    PipelineRunResponse,
    PublishedWorkflowStage,
)
from repody_core.settings import get_settings
from repody_core.worker import begin_extraction_credit, finalize_idp_stage_task


def _submission_app(gateway: Any, storage: Any, entitlements: Any) -> FastAPI:
    app = create_app()
    app.dependency_overrides[get_dispatcher] = lambda: gateway
    app.dependency_overrides[get_case_storage] = lambda: storage
    app.dependency_overrides[get_entitlement_provider] = lambda: entitlements
    return app


async def test_draft_preview_binds_samples_once_and_rejects_changed_templates(
    db_session: Any, core_gateway: Any, core_storage: Any, entitlement_factory: Any
) -> None:
    app = _submission_app(core_gateway, core_storage, entitlement_factory(("idp",)))
    app.dependency_overrides[optional_user] = lambda: CoreUser(
        "maker", frozenset({"admin"}), "tenant-a"
    )
    samples = [
        ("files", ("second.pdf", b"%PDF-receipt", "application/pdf")),
        ("files", ("first.pdf", b"%PDF-invoice", "application/pdf")),
    ]
    templates = [
        {"id": "receipt", "markdownExtraction": True},
        {"id": "invoice", "markdownExtraction": True},
    ]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:

        async def preview(documents: list[dict[str, Any]]) -> Any:
            stage = {"kind": "idp_draft", "documents": documents, "locale": "fr", "timezone": "UTC"}
            return await client.post(
                "/v1/pipelines",
                headers={"Idempotency-Key": "preview"},
                data={"launch": json.dumps({"stages": [stage]})},
                files=samples,
            )

        for invalid in ([], templates[:1], [templates[0]] * 2, [templates[0], {"id": "empty"}]):
            assert (await preview(invalid)).status_code == 422
        assert not core_storage.objects
        assert not core_storage.deleted_keys
        first = await preview(templates)
        assert first.status_code == 202, first.text
        run = first.json()
        assert (await preview(templates)).json()["id"] == run["id"]
        assert (await preview(templates[::-1])).status_code == 422
        assert len(core_gateway.dispatched) == 1
        assert len(core_storage.objects) == 2
        assert (await client.get("/v1/cases")).json()["total"] == 1
        [stage] = run["stages"]
        assert (stage["kind"], stage["locale"], stage["timezone"]) == ("idp_documents", "fr", "UTC")
        case = (await client.get(f"/v1/cases/{run['case_id']}")).json()
        by_position = {a["position"]: a["id"] for a in case["artifacts"]}
        assert {d["template"]["id"]: d["artifact_id"] for d in stage["documents"]} == {
            "receipt": by_position[0],
            "invoice": by_position[1],
        }


async def test_launch_retries_share_case_sources_run_and_reservation(
    db_session: Any,
    core_gateway: Any,
    core_storage: Any,
    entitlement_factory: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "credits_enforced", True)
    monkeypatch.setattr(get_settings(), "credit_page_limit", 2)
    app = _submission_app(core_gateway, core_storage, entitlement_factory(("idp", "fraud")))
    admin = CoreUser("maker", frozenset({"admin"}), "tenant-a")
    actor = admin
    app.dependency_overrides[optional_user] = lambda: actor

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post(
            "/v1/workflows",
            json={
                "name": "Receipts",
                "definition": {"documents": [{"id": "receipt", "markdownExtraction": True}]},
            },
        )
        workflow_id = created.json()["id"]
        published = await client.post(
            f"/v1/workflows/{workflow_id}/publish", json={"expected_revision": 1}
        )
        assert published.status_code == 200
        launch = {
            "external_ref": "batch-1",
            "input_payload": {"total": 37},
            "stages": [
                {"kind": "fraud_pre_check"},
                {
                    "kind": "idp_workflow",
                    "workflow_id": workflow_id,
                    "workflow_version": 1,
                    "template_ids": ["receipt"],
                },
                {"kind": "four_eyes_gate"},
            ],
        }

        async def submit(content: bytes = b"%PDF-receipt", **changes: object) -> Any:
            return await client.post(
                "/v1/pipelines",
                headers={"Idempotency-Key": "launch-1"},
                data={"launch": json.dumps(launch | changes)},
                files={"files": ("receipt.pdf", content, "application/pdf")},
            )

        assert (await submit()).status_code == 402
        assert not core_storage.objects
        assert not core_gateway.dispatched
        assert (await client.get("/v1/cases")).json()["total"] == 0

        actor = CoreUser("admin", frozenset({"platform_admin"}))
        grant = await client.post(
            "/v1/credits/grants",
            headers={"Idempotency-Key": "grant-1"},
            json={"account_id": "tenant-a", "amount": 2, "note": "Launch test"},
        )
        assert grant.status_code == 201
        actor = admin
        first, concurrent = await asyncio.gather(submit(), submit())
        replay = await submit()
        for response in (first, concurrent, replay):
            assert response.status_code == 202, response.text
            assert response.json()["id"] == first.json()["id"]
            assert response.json()["case_id"] == first.json()["case_id"]
        assert (await submit(input_payload={"total": 38})).status_code == 422
        assert (await submit(b"%PDF-changed")).status_code == 422
        assert (await submit(stages=[{"kind": "four_eyes_gate"}])).status_code == 422
        assert len(core_gateway.dispatched) == len(core_storage.objects) == 1
        assert (await client.get("/v1/cases")).json()["total"] == 1
        actor = CoreUser("admin", frozenset({"platform_admin"}))
        usage = await client.get("/v1/credits/usage", params={"account_id": "tenant-a"})
        assert usage.json()["accounts"][0]["held"] == 2


async def test_review_launch_requires_a_scoped_key_and_new_approval(
    db_session: Any, core_gateway: Any, core_storage: Any, entitlement_factory: Any
) -> None:
    app = _submission_app(core_gateway, core_storage, entitlement_factory(("fraud",)))
    actor = CoreUser("maker", frozenset({"admin"}), "tenant-a")
    app.dependency_overrides[optional_user] = lambda: actor

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:

        async def submit(key: str, **gate: str) -> Any:
            return await client.post(
                "/v1/pipelines",
                headers={"Idempotency-Key": key},
                data={"launch": json.dumps({"stages": [{"kind": "four_eyes_gate", **gate}]})},
            )

        assert (await submit(" ")).status_code == 422
        assert (await submit("review", approval_id="apr-foreign")).status_code == 422
        first = await submit("review")
        assert first.status_code == 202
        assert (await submit("review")).json()["id"] == first.json()["id"]
        actor = CoreUser("viewer", frozenset({"viewer"}), "tenant-a")
        assert (await submit("review")).status_code == 403
        actor = CoreUser("other", frozenset({"operator"}), "tenant-a")
        other = await submit("review")
        assert other.status_code == 202
        actor = CoreUser("maker", frozenset({"operator"}), "tenant-b")
        tenant = await submit("review")
        assert tenant.status_code == 202
        assert len({r.json()["case_id"] for r in (first, other, tenant)}) == 3
        assert len(core_gateway.dispatched) == 3
        assert not core_storage.objects


async def test_direct_workflow_submission_is_tenant_scoped_atomic_and_idempotent(
    db_session: Any, core_gateway: Any, core_storage: Any, entitlement_factory: Any
) -> None:
    app = _submission_app(core_gateway, core_storage, entitlement_factory(("idp",)))
    actor = CoreUser(subject="integration", roles=frozenset({"admin"}), client="tenant-a")
    app.dependency_overrides[optional_user] = lambda: actor
    admin = actor

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post(
            "/v1/workflows",
            json={
                "name": "Statements",
                "definition": {
                    "documents": [
                        {"id": "invoice", "markdownExtraction": True},
                        {"id": "receipt", "markdownExtraction": True},
                    ]
                },
            },
        )
        assert created.status_code == 201
        workflow = f"/v1/workflows/{created.json()['id']}"
        url = f"{workflow}/runs"
        files = [
            ("files", ("receipt.pdf", b"%PDF-receipt", "application/pdf")),
            ("files", ("invoice.pdf", b"%PDF-invoice", "application/pdf")),
        ]
        assignment = {"documents": ["receipt", "invoice"], "external_ref": "batch-10"}
        headers = {"Idempotency-Key": "submission-1"}
        assert (await client.post(url, data=assignment, files=files)).status_code == 409
        assert (
            await client.post(f"{workflow}/publish", json={"expected_revision": 1})
        ).status_code == 200
        assert (
            await client.post(url, data={"documents": ["receipt"]}, files=files)
        ).status_code == 422
        assert (
            await client.post(url, data={"documents": ["receipt", "receipt"]}, files=files)
        ).status_code == 422
        assert (
            await client.post(url, data=assignment | {"workflow_version": "2"}, files=files)
        ).status_code == 404

        actor = CoreUser("viewer", frozenset({"viewer"}), "tenant-a")
        assert (await client.post(url, data=assignment, files=files)).status_code == 403
        actor = CoreUser("other", frozenset({"operator"}), "tenant-b")
        assert (await client.post(url, data=assignment, files=files)).status_code == 404
        assert core_storage.objects == {}
        assert core_gateway.dispatched == []

        actor = admin
        large_draft = await client.post(
            "/v1/workflows",
            json={
                "name": "Large template",
                "definition": {
                    "documents": [
                        {
                            "id": "invoice",
                            "markdownExtraction": True,
                            "extractionIclExamples": [{"input": "x" * 15_000, "output": "{}"}],
                        }
                    ]
                },
            },
        )
        assert large_draft.status_code == 201
        large_workflow = f"/v1/workflows/{large_draft.json()['id']}"
        published = await client.post(f"{large_workflow}/publish", json={"expected_revision": 1})
        assert published.status_code == 200
        too_large = await client.post(
            f"{large_workflow}/runs",
            data={"documents": ["invoice"] * 20},
            files=[files[1]] * 20,
        )
        assert too_large.status_code == 422
        assert "task payload limit" in too_large.json()["detail"]
        assert core_storage.objects == {}
        assert len(core_storage.deleted_keys) == 20
        assert (await client.get("/v1/cases")).json()["total"] == 0

        first, retry = await asyncio.gather(
            client.post(url, data=assignment, files=files, headers=headers),
            client.post(url, data=assignment, files=files, headers=headers),
        )
        assert first.status_code == retry.status_code == 202
        run = first.json()
        assert retry.json()["id"] == run["id"]
        assert retry.json()["case_id"] == run["case_id"]
        for options, documents in [
            (assignment, files[::-1]),
            (assignment | {"documents": ["invoice", "receipt"]}, files),
            (assignment | {"external_ref": "batch-11"}, files),
            (assignment | {"workflow_version": "1"}, files),
        ]:
            changed = await client.post(url, data=options, files=documents, headers=headers)
            assert changed.status_code == 422
            assert "Idempotency-Key" in changed.json()["detail"]
        assert len(core_storage.objects) == 2
        assert len(core_gateway.dispatched) == 1
        assert (await client.get("/v1/cases")).json()["total"] == 1
        status_url = first.url.join(first.headers["Location"])
        stage = (await client.get(status_url)).json()["stages"][0]
        assert stage["workflow_version"] == 1
        assert [entry["template"]["id"] for entry in stage["documents"]] == ["receipt", "invoice"]

        # "Latest" is resolved for a new submission only, never for an exact replay.
        edited = await client.put(
            f"{workflow}/draft",
            json={
                "name": "Revised statements",
                "expected_revision": 1,
                "definition": {"documents": [{"id": "new", "markdownExtraction": True}]},
            },
        )
        assert edited.status_code == 200
        published = await client.post(f"{workflow}/publish", json={"expected_revision": 2})
        assert published.status_code == 200
        replay = await client.post(url, data=assignment, files=files, headers=headers)
        assert replay.status_code == 202
        assert replay.json()["id"] == run["id"]
        assert replay.json()["stages"][0]["workflow_version"] == 1
        assert len(core_gateway.dispatched) == 1

        case = (await client.get(f"/v1/cases/{run['case_id']}")).json()
        assert case["external_ref"] == "batch-10"
        assert case["account_id"] == "tenant-a"
        for uploaded, entry in zip(files, stage["documents"], strict=True):
            artifact = await client.get(f"/v1/cases/{case['id']}/artifacts/{entry['artifact_id']}")
            assert artifact.content == uploaded[1][1]

        actor = CoreUser("other", frozenset({"operator"}), "tenant-b")
        assert (await client.get(status_url)).status_code == 404
        actor = admin
        app.dependency_overrides[get_entitlement_provider] = lambda: entitlement_factory(("fraud",))
        assert (await client.post(url, data=assignment, files=files)).status_code == 403


async def test_a_finished_run_is_run_again_once_with_the_workflow_published_now(
    core_store: CoreStore,
    core_gateway: Any,
    core_storage: Any,
    entitlement_factory: Any,
) -> None:
    app = _submission_app(core_gateway, core_storage, entitlement_factory(("idp",)))
    actor = CoreUser("maker", frozenset({"admin"}), "tenant-a")
    app.dependency_overrides[optional_user] = lambda: actor
    definition = {"documents": [{"id": "receipt", "markdownExtraction": True}]}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:

        async def case_status(case_id: str) -> str:
            return (await client.get(f"/v1/cases/{case_id}")).json()["status"]

        workflow = (
            await client.post("/v1/workflows", json={"name": "Receipts", "definition": definition})
        ).json()
        publish = f"/v1/workflows/{workflow['id']}/publish"
        assert (await client.post(publish, json={"expected_revision": 1})).status_code == 200
        first = (
            await client.post(
                f"/v1/workflows/{workflow['id']}/runs",
                data={"documents": ["receipt"]},
                files=[("files", ("a.pdf", b"%PDF-receipt", "application/pdf"))],
            )
        ).json()
        rerun = f"/v1/pipelines/{first['id']}/rerun"
        assert (await client.post(rerun)).status_code == 409  # still in progress

        await core_store.set_pipeline_status(first["id"], "failed", error="unreadable")
        assert await case_status(first["case_id"]) == "failed"
        changed = await client.put(
            f"/v1/workflows/{workflow['id']}/draft",
            json={
                "name": "Receipts",
                "definition": definition | {"locale": "fr", "always_approve": True},
                "expected_revision": 1,
            },
        )
        assert changed.status_code == 200, changed.text
        revision = changed.json()["revision"]
        assert (await client.post(publish, json={"expected_revision": revision})).is_success

        actor = CoreUser("other", frozenset({"operator"}), "tenant-b")
        assert (await client.post(rerun)).status_code == 404
        actor = CoreUser("maker", frozenset({"admin"}), "tenant-a")
        replies = await asyncio.gather(client.post(rerun), client.post(rerun))
        assert [reply.status_code for reply in replies] == [202, 202]
        [second, repeated] = [reply.json() for reply in replies]
        assert second["id"] == repeated["id"] != first["id"]
        assert second["case_id"] == first["case_id"]
        [stage] = second["stages"]
        assert (stage["workflow_version"], stage["locale"], stage["always_approve"]) == (
            2,
            "fr",
            True,
        )
        assert (
            stage["documents"][0]["artifact_id"]
            == (first["stages"][0]["documents"][0]["artifact_id"])
        )
        assert await case_status(first["case_id"]) == "in_progress"

        # A rule rejected it: it can be run again. A person rejected it: it cannot.
        await core_store.set_pipeline_status(second["id"], "rejected")
        third = await client.post(f"/v1/pipelines/{second['id']}/rerun")
        assert third.status_code == 202, third.text
        await core_store.set_pipeline_status(third.json()["id"], "failed")
        await core_store.create_approval(
            approval_id="apv-manual",
            case_id=first["case_id"],
            stage_name="four_eyes_gate",
            payload_snapshot={},
            payload_sha256="a" * 64,
            actor_sub="maker",
            account_id="tenant-a",
        )
        refused = await client.post(f"/v1/pipelines/{third.json()['id']}/rerun")
        assert refused.status_code == 409, refused.text


async def test_documents_are_replaced_and_added_and_the_case_is_read_again(
    core_store: CoreStore,
    core_gateway: Any,
    core_storage: Any,
    entitlement_factory: Any,
) -> None:
    app = _submission_app(core_gateway, core_storage, entitlement_factory(("idp",)))
    actor = CoreUser("maker", frozenset({"admin"}), "tenant-a")
    app.dependency_overrides[optional_user] = lambda: actor
    definition = {"documents": [{"id": "receipt", "markdownExtraction": True}]}
    right = [("files", ("a.pdf", b"%PDF-right", "application/pdf"))]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        workflow = (
            await client.post("/v1/workflows", json={"name": "Receipts", "definition": definition})
        ).json()
        publish = f"/v1/workflows/{workflow['id']}/publish"
        assert (await client.post(publish, json={"expected_revision": 1})).is_success
        first = (
            await client.post(
                f"/v1/workflows/{workflow['id']}/runs",
                data={"documents": ["receipt", "receipt"]},
                files=[
                    ("files", ("a.pdf", b"%PDF-wrong", "application/pdf")),
                    ("files", ("b.pdf", b"%PDF-kept", "application/pdf")),
                ],
            )
        ).json()
        wrong, kept = [d["artifact_id"] for d in first["stages"][0]["documents"]]
        await core_store.set_pipeline_status(first["id"], "failed", error="unreadable")

        rerun = f"/v1/pipelines/{first['id']}/rerun"
        stored = len(core_storage.objects)
        for replaces, files in [([], right), ([wrong], []), (["art-other"], right)]:
            refused = await client.post(rerun, data={"replaces": replaces}, files=files)
            assert refused.status_code == 422, refused.text
        assert len(core_storage.objects) == stored

        replies = await asyncio.gather(
            *(client.post(rerun, data={"replaces": [wrong]}, files=right) for _ in range(2))
        )
        assert [reply.status_code for reply in replies] == [202, 202], replies[0].text
        second = replies[0].json()
        assert second["id"] == replies[1].json()["id"]
        assert len(core_storage.objects) == stored + 1

        replacement, unchanged = [d["artifact_id"] for d in second["stages"][0]["documents"]]
        assert unchanged == kept
        read = {a.artifact_id for a in core_gateway.dispatched[-1].case.artifacts}
        assert read == {replacement, kept}
        case = (await client.get(f"/v1/cases/{first['case_id']}")).json()
        documents = {a["id"]: a["superseded_by"] for a in case["artifacts"]}
        assert documents == {wrong: replacement, kept: None, replacement: None}
        for document, content in [(wrong, b"%PDF-wrong"), (replacement, b"%PDF-right")]:
            url = f"/v1/cases/{case['id']}/artifacts/{document}"
            assert (await client.get(url)).content == content

        extra = [("files", ("c.pdf", b"%PDF-extra", "application/pdf"))]
        await core_store.set_pipeline_status(second["id"], "failed", error="unreadable")
        rerun = f"/v1/pipelines/{second['id']}/rerun"
        for adds, files in [(["receipt"], []), (["other"], extra), (["receipt"] * 2, extra)]:
            refused = await client.post(rerun, data={"adds": adds}, files=files)
            assert refused.status_code == 422, refused.text
        replies = await asyncio.gather(
            *(client.post(rerun, data={"adds": ["receipt"]}, files=extra) for _ in range(2))
        )
        assert [reply.status_code for reply in replies] == [202, 202], replies[0].text
        third = replies[0].json()
        assert third["id"] == replies[1].json()["id"]
        *before, added = [d["artifact_id"] for d in third["stages"][0]["documents"]]
        assert before == [replacement, kept]
        case = (await client.get(f"/v1/cases/{first['case_id']}")).json()
        assert [a["id"] for a in case["artifacts"] if not a["superseded_by"]] == [*before, added]
        assert len(core_storage.objects) == stored + 2

        # The replaced document cannot come back in a later run.
        await core_store.set_pipeline_status(third["id"], "failed", error="unreadable")
        again = await client.post(
            f"/v1/pipelines/{third['id']}/rerun", data={"replaces": [wrong]}, files=right
        )
        assert again.status_code == 422


def _pdf(widths: list[int]) -> bytes:
    with PdfWriter() as writer, io.BytesIO() as out:
        for width in widths:
            writer.add_blank_page(width=width, height=100)
        writer.write(out)
        return out.getvalue()


@pytest.mark.parametrize(
    ("starts", "credits", "later", "cases"),
    [
        pytest.param([1, 3], 100, "generic", 2, id="each invoice gets its case"),
        pytest.param([1, 3], 5, "generic", 2, id="exact credits transfer from parent hold"),
        pytest.param(
            [1, 3], 7, "generic", 2, id="tight credits split cleanly without double charge"
        ),
        pytest.param([], 100, "generic", 0, id="a page leaves a doubt"),
        pytest.param([1, 3], 100, "invoice", 0, id="the file is still to be inspected"),
    ],
)
async def test_a_file_of_several_invoices_is_split_into_cases(
    core_store: CoreStore,
    core_gateway: Any,
    core_storage: Any,
    entitlement_factory: Any,
    monkeypatch: pytest.MonkeyPatch,
    starts: list[int],
    credits: int,
    later: str,
    cases: int,
) -> None:
    licence = entitlement_factory(("idp", "fraud"))
    monkeypatch.setattr(get_settings(), "credits_enforced", True)
    monkeypatch.setattr("repody_core.worker.get_case_storage", lambda: core_storage)
    monkeypatch.setattr("repody_core.worker.EnvEntitlementProvider", lambda: licence)
    app = _submission_app(core_gateway, core_storage, licence)
    admin = CoreUser("maker", frozenset({"admin"}), "tenant-a")
    actor = CoreUser("admin", frozenset({"platform_admin"}))
    app.dependency_overrides[optional_user] = lambda: actor
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post(
            "/v1/credits/grants",
            headers={"Idempotency-Key": "grant"},
            json={"account_id": "tenant-a", "amount": credits, "note": "test"},
        )
        actor = admin
        schema = [{"name": "total", "templateType": "number"}]
        definition = {"documents": [{"id": "bill", "expectedKind": "invoice", "schema": schema}]}
        workflow = (
            await client.post("/v1/workflows", json={"name": "Bills", "definition": definition})
        ).json()
        publish = f"/v1/workflows/{workflow['id']}/publish"
        assert (await client.post(publish, json={"expected_revision": 1})).is_success
        launch = {
            "external_ref": "scan-7",
            "stages": [
                {"kind": "fraud_pre_check"},
                {
                    "kind": "idp_workflow",
                    "workflow_id": workflow["id"],
                    "workflow_version": 1,
                    "template_ids": ["bill"],
                },
                {"kind": "fraud_post_verify", "document_type": later},
            ],
        }
        launched = await client.post(
            "/v1/pipelines",
            headers={"Idempotency-Key": "launch"},
            data={"launch": json.dumps(launch)},
            files={"files": ("scan.pdf", _pdf([101, 102, 103, 104, 105]), "application/pdf")},
        )
        assert launched.status_code == 202, launched.text
        run = PipelineRunResponse.model_validate(launched.json())
        # A later version does not change how the rest of this file is read.
        assert (await client.post(publish, json={"expected_revision": 1})).is_success

        stage = run.stages[1]
        assert isinstance(stage, PublishedWorkflowStage)
        source = stage.documents[0].artifact_id
        meta = ExtractionMeta(
            fields_extracted=1,
            pages_sent=5,
            pages_rendered=5,
            invoice_count=2,
            invoice_starts=starts,
        )
        raw = IdpDocumentExtraction(fields={"total": 42}, meta=meta).model_dump_json().encode()
        await core_storage.put("idp/report.json", raw, "application/json")
        report = ArtifactRef(
            artifact_id="rep-1",
            module="idp",
            kind="json_report",
            storage_key="idp/report.json",
            sha256=hashlib.sha256(raw).hexdigest(),
            mime_type="application/json",
            byte_size=len(raw),
            source_artifact_id=source,
        )
        payload = FinalizeIdpStageInput(
            pipeline_id=run.id,
            case_id=run.case_id,
            account_id="tenant-a",
            stage_index=1,
            stage=stage,
            extraction_results=[
                IdpExtractDocumentOutput(report=report, pages_processed=5, requires_review=True)
            ],
        )
        begin = ExtractionCreditStart(pipeline_id=run.id, account_id="tenant-a", stage_index=1)
        assert (await begin_extraction_credit(begin, MagicMock(spec=Context))).accepted
        done = await finalize_idp_stage_task(payload, MagicMock(spec=Context))
        assert await finalize_idp_stage_task(payload, MagicMock(spec=Context)) == done
        assert (done.status, done.requires_four_eyes) == (
            ("split", False) if cases == 2 else ("warning", True)
        )

        split = (await client.get(f"/v1/pipelines/{run.id}")).json()["stage_results"][0]["output"]
        parts = split.get("split_into", [])
        assert [
            (part["external_ref"], part["first_page"], part["last_page"]) for part in parts
        ] == [
            ("scan-7 · 1/2", 1, 2),
            ("scan-7 · 2/2", 3, 5),
        ][:cases]
        found = (await client.get("/v1/cases")).json()
        assert found["total"] == 1 + cases
        assert len(core_gateway.dispatched) == 1  # the recovery cron starts the others
        for part, widths in zip(parts, ([101, 102], [103, 104, 105]), strict=False):
            case = (await client.get(f"/v1/cases/{part['case_id']}")).json()
            [artifact] = case["artifacts"]
            assert artifact["page_count"] == len(widths)
            data, _ = core_storage.objects[(artifact["bucket"], artifact["storage_key"])]
            pages = PdfReader(io.BytesIO(data)).pages
            assert [int(page.mediabox.width) for page in pages] == widths
            [child] = (await client.get(f"/v1/cases/{part['case_id']}/pipelines")).json()
            assert [item["kind"] for item in child["stages"]] == [
                "fraud_pre_check",
                "published_idp_workflow",
                "fraud_post_verify",
            ]
            assert child["stages"][1]["workflow_version"] == 1
            assert child["status"] == "queued"
        # The pages are charged once, where they are read for good.
        usage = (await client.get("/v1/credits/usage")).json()["accounts"]
        assert sum(row["pages_charged"] for row in usage) == (0 if cases == 2 else 5)
        if cases == 2:
            # CORE-01 proof: drive every split child through terminal settlement and assert exact
            # 5-page total billing with zero residual holds (never 7 credits for 5 unique pages).
            for part, page_count in zip(parts, (2, 3), strict=True):
                [child_run] = (await client.get(f"/v1/cases/{part['case_id']}/pipelines")).json()
                child_stage = PublishedWorkflowStage.model_validate(child_run["stages"][1])
                child_src = child_stage.documents[0].artifact_id
                child_meta = ExtractionMeta(
                    fields_extracted=1, pages_sent=page_count, pages_rendered=page_count
                )
                child_raw = (
                    IdpDocumentExtraction(fields={"total": 21}, meta=child_meta)
                    .model_dump_json()
                    .encode()
                )
                child_key = f"idp/report-{part['case_id']}.json"
                await core_storage.put(child_key, child_raw, "application/json")
                child_report = ArtifactRef(
                    artifact_id=f"rep-{part['case_id']}",
                    module="idp",
                    kind="json_report",
                    storage_key=child_key,
                    sha256=hashlib.sha256(child_raw).hexdigest(),
                    mime_type="application/json",
                    byte_size=len(child_raw),
                    source_artifact_id=child_src,
                )
                child_begin = ExtractionCreditStart(
                    pipeline_id=child_run["id"], account_id="tenant-a", stage_index=1
                )
                assert (
                    await begin_extraction_credit(child_begin, MagicMock(spec=Context))
                ).accepted
                await finalize_idp_stage_task(
                    FinalizeIdpStageInput(
                        pipeline_id=child_run["id"],
                        case_id=part["case_id"],
                        account_id="tenant-a",
                        stage_index=1,
                        stage=child_stage,
                        extraction_results=[
                            IdpExtractDocumentOutput(
                                report=child_report,
                                pages_processed=page_count,
                                requires_review=False,
                            )
                        ],
                    ),
                    MagicMock(spec=Context),
                )
            settled = (await client.get("/v1/credits/usage")).json()["accounts"]
            assert [(row["pages_charged"], row["held"], row["balance"]) for row in settled] == [
                (5, 0, credits - 5)
            ]


async def test_split_respects_fraud_limit_cancellation_and_run_scoped_keys(
    core_store: CoreStore,
    core_gateway: Any,
    core_storage: Any,
    entitlement_factory: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CORE-02 regressions: fraud hourly limit on splits, mid-split cancel leaves 0 orphans."""
    licence = entitlement_factory(("idp", "fraud"))
    monkeypatch.setattr(get_settings(), "credits_enforced", True)
    monkeypatch.setattr(get_settings(), "fraud_scans_per_hour", 2)
    monkeypatch.setattr("repody_core.worker.get_case_storage", lambda: core_storage)
    monkeypatch.setattr("repody_core.worker.EnvEntitlementProvider", lambda: licence)
    app = _submission_app(core_gateway, core_storage, licence)
    admin = CoreUser("maker", frozenset({"admin"}), "tenant-split-2")
    actor = CoreUser("admin", frozenset({"platform_admin"}))
    app.dependency_overrides[optional_user] = lambda: actor
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post(
            "/v1/credits/grants",
            headers={"Idempotency-Key": "grant-split-2"},
            json={"account_id": "tenant-split-2", "amount": 20, "note": "test"},
        )
        actor = admin
        schema = [{"name": "total", "templateType": "number"}]
        definition = {"documents": [{"id": "bill", "expectedKind": "invoice", "schema": schema}]}
        workflow = (
            await client.post("/v1/workflows", json={"name": "Bills", "definition": definition})
        ).json()
        assert (
            await client.post(
                f"/v1/workflows/{workflow['id']}/publish", json={"expected_revision": 1}
            )
        ).is_success
        launch = {
            "external_ref": "scan-limit",
            "stages": [
                {"kind": "fraud_pre_check"},
                {
                    "kind": "idp_workflow",
                    "workflow_id": workflow["id"],
                    "workflow_version": 1,
                    "template_ids": ["bill"],
                },
            ],
        }
        launched = await client.post(
            "/v1/pipelines",
            headers={"Idempotency-Key": "launch-limit"},
            data={"launch": json.dumps(launch)},
            files={"files": ("scan.pdf", _pdf([101, 102, 103, 104, 105]), "application/pdf")},
        )
        assert launched.status_code == 202, launched.text
        run = PipelineRunResponse.model_validate(launched.json())
        stage = run.stages[1]
        assert isinstance(stage, PublishedWorkflowStage)
        source = stage.documents[0].artifact_id
        meta = ExtractionMeta(
            fields_extracted=1,
            pages_sent=5,
            pages_rendered=5,
            invoice_count=2,
            invoice_starts=[1, 3],
        )
        raw = IdpDocumentExtraction(fields={"total": 42}, meta=meta).model_dump_json().encode()
        await core_storage.put("idp/report-limit.json", raw, "application/json")
        report = ArtifactRef(
            artifact_id="rep-limit",
            module="idp",
            kind="json_report",
            storage_key="idp/report-limit.json",
            sha256=hashlib.sha256(raw).hexdigest(),
            mime_type="application/json",
            byte_size=len(raw),
            source_artifact_id=source,
        )
        payload = FinalizeIdpStageInput(
            pipeline_id=run.id,
            case_id=run.case_id,
            account_id="tenant-split-2",
            stage_index=1,
            stage=stage,
            extraction_results=[
                IdpExtractDocumentOutput(report=report, pages_processed=5, requires_review=True)
            ],
        )
        begin = ExtractionCreditStart(
            pipeline_id=run.id, account_id="tenant-split-2", stage_index=1
        )
        assert (await begin_extraction_credit(begin, MagicMock(spec=Context))).accepted

        # 1 parent fraud run + 2 split child fraud runs = 3 > limit(2): atomic rollback -> 0 children,
        # S3 cleaned up, parent billed once (5 pages).
        objects_before = set(core_storage.objects)
        done = await finalize_idp_stage_task(payload, MagicMock(spec=Context))
        assert (done.status, done.requires_four_eyes) == ("warning", True)
        assert (await client.get("/v1/cases")).json()["total"] == 1
        assert set(core_storage.objects) == objects_before
        [usage] = (await client.get("/v1/credits/usage")).json()["accounts"]
        assert (usage["pages_charged"], usage["held"], usage["balance"]) == (5, 0, 15)

        # Mid-split cancellation: cancelling parent before finalize commits 0 children and fails fast.
        monkeypatch.setattr(get_settings(), "fraud_scans_per_hour", 50)
        launched2 = await client.post(
            "/v1/pipelines",
            headers={"Idempotency-Key": "launch-cancel"},
            data={"launch": json.dumps(launch)},
            files={"files": ("scan2.pdf", _pdf([101, 102, 103]), "application/pdf")},
        )
        assert launched2.status_code == 202, launched2.text
        run2 = PipelineRunResponse.model_validate(launched2.json())
        stage2 = run2.stages[1]
        assert isinstance(stage2, PublishedWorkflowStage)
        begin2 = ExtractionCreditStart(
            pipeline_id=run2.id, account_id="tenant-split-2", stage_index=1
        )
        assert (await begin_extraction_credit(begin2, MagicMock(spec=Context))).accepted
        assert (await client.post(f"/v1/pipelines/{run2.id}/cancel")).status_code == 200
        payload2 = FinalizeIdpStageInput(
            pipeline_id=run2.id,
            case_id=run2.case_id,
            account_id="tenant-split-2",
            stage_index=1,
            stage=stage2,
            extraction_results=[
                IdpExtractDocumentOutput(
                    report=report.model_copy(
                        update={"source_artifact_id": stage2.documents[0].artifact_id}
                    ),
                    pages_processed=3,
                    requires_review=True,
                )
            ],
        )
        objects_before_cancel = set(core_storage.objects)
        with pytest.raises(NonRetryableError):
            await finalize_idp_stage_task(payload2, MagicMock(spec=Context))
        assert (await client.get("/v1/cases")).json()["total"] == 2
        assert set(core_storage.objects) == objects_before_cancel
