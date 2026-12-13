"""Tests for Core control-plane routes: Fraud scans, stage results, artifacts, and cancellation."""

import hashlib
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from repody_common.contracts import ArtifactRef, FraudFinding
from repody_common.storage import StorageUnavailableError
from repody_core.api.deps import (
    get_case_storage,
    get_dispatcher,
    get_entitlement_provider,
    get_store,
)
from repody_core.app import cases as app_cases
from repody_core.main import create_app
from repody_core.schemas.cases import CreateCaseRequest
from repody_core.schemas.pipelines import PipelineStageRecord


def _build_client_app(
    core_store: Any,
    core_gateway: Any,
    entitlements: Any,
    storage: Any,
) -> Any:
    app = create_app()
    app.dependency_overrides[get_store] = lambda: core_store
    app.dependency_overrides[get_dispatcher] = lambda: core_gateway
    app.dependency_overrides[get_entitlement_provider] = lambda: entitlements
    app.dependency_overrides[get_case_storage] = lambda: storage
    return app


async def test_fraud_scan_submission_is_idempotent_and_serves_stage_results_and_artifacts(
    core_store: Any,
    core_gateway: Any,
    core_storage: Any,
    entitlement_factory: Any,
) -> None:
    storage = core_storage
    app = _build_client_app(core_store, core_gateway, entitlement_factory(("fraud",)), storage)

    pdf_bytes = b"%PDF-1.7\n1 0 obj <<>> endobj\n%%EOF\n"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        no_document = await client.post("/v1/fraud/scans", data={"extracted_data": '{"total":100}'})
        assert no_document.status_code == 422
        assert (await client.get("/v1/cases")).json()["total"] == 0
        first = await client.post(
            "/v1/fraud/scans",
            headers={"X-Dev-User": "alice", "Idempotency-Key": "idem-scan-1"},
            data={"document_type": "invoice", "locale": "de-DE"},
            files=[("files", ("invoice.pdf", pdf_bytes, "application/pdf"))],
        )
        assert first.status_code == 202, first.text
        job = first.json()
        assert first.headers["location"] == f"scans/{job['id']}"
        assert first.url.join(first.headers["location"]).path == f"/v1/fraud/scans/{job['id']}"
        assert len(core_gateway.dispatched) == 1
        assert core_gateway.dispatched[0].stages[0].kind == "fraud_scan"

        # Repeating the same Idempotency-Key returns the original job without re-dispatching.
        second = await client.post(
            "/v1/fraud/scans",
            headers={"X-Dev-User": "alice", "Idempotency-Key": "idem-scan-1"},
            data={"document_type": "invoice", "locale": "de-DE"},
            files=[("files", ("invoice.pdf", pdf_bytes, "application/pdf"))],
        )
        assert second.status_code == 202
        assert second.json()["id"] == job["id"]
        for locale, content in [("fr-FR", pdf_bytes), ("de-DE", pdf_bytes + b"changed")]:
            changed = await client.post(
                "/v1/fraud/scans",
                headers={"X-Dev-User": "alice", "Idempotency-Key": "idem-scan-1"},
                data={"document_type": "invoice", "locale": locale},
                files=[("files", ("invoice.pdf", content, "application/pdf"))],
            )
            assert changed.status_code == 422
            assert "Idempotency-Key" in changed.json()["detail"]
        assert len(core_gateway.dispatched) == 1

        # Simulate the Fraud worker returning stage output + generated preview artifact in another bucket.
        preview_bytes = b"\x89PNG\r\n\x1a\npreview-body"
        storage.objects[("fraud-artifacts", "fraud/frd-1/preview.png")] = (
            preview_bytes,
            "image/png",
        )
        preview_ref = ArtifactRef(
            artifact_id="art-preview-1",
            module="fraud",
            kind="page_preview",
            storage_key="fraud/frd-1/preview.png",
            bucket="fraud-artifacts",
            sha256=hashlib.sha256(preview_bytes).hexdigest(),
            mime_type="image/png",
            byte_size=len(preview_bytes),
            page=1,
        )
        finding = FraudFinding(
            detector="financial_math",
            code="MATH_TOTAL_MISMATCH",
            severity="high",
            title="Total mismatch",
            detail="Expected 100 != 200.",
        )
        await core_store.record_stage_result(
            PipelineStageRecord(
                pipeline_id=job["pipeline_id"],
                case_id=job["case_id"],
                account_id=None,
                stage_index=0,
                stage_kind="fraud_scan",
                analysis_id="frd-1",
                risk_score=72,
                severity="high",
                requires_four_eyes=True,
                output={
                    "analysis_id": "frd-1",
                    "document_type": "invoice",
                    "source_filenames": ["invoice.pdf"],
                    "findings": [finding.model_dump(mode="json")],
                    "generated_artifacts": [preview_ref.model_dump(mode="json")],
                },
                generated_artifacts=[preview_ref],
            )
        )
        await core_store.set_pipeline_status(job["pipeline_id"], "done")

        polled = await client.get(f"/v1/fraud/scans/{job['id']}")
        assert polled.status_code == 200
        assert polled.json()["status"] == "done"
        assert polled.json()["analysis_id"] == "frd-1"

        listed = await client.get("/v1/fraud/analyses", params={"severity": "high", "q": "invoice"})
        assert listed.status_code == 200
        body = listed.json()
        assert body["total"] == 1
        assert body["counts_by_severity"]["high"] == 1
        assert body["requires_four_eyes_count"] == 1
        assert body["items"][0]["id"] == "frd-1"

        detail = await client.get("/v1/fraud/analyses/frd-1")
        assert detail.status_code == 200
        assert detail.json()["findings"][0]["code"] == "MATH_TOTAL_MISMATCH"

        # Authenticated artifact download works via both Fraud analysis and Case routes.
        art_via_fraud = await client.get("/v1/fraud/analyses/frd-1/artifacts/art-preview-1")
        assert art_via_fraud.status_code == 200
        assert art_via_fraud.content == preview_bytes
        assert art_via_fraud.headers["cache-control"] == "private, max-age=86400"

        art_via_case = await client.get(f"/v1/cases/{job['case_id']}/artifacts/art-preview-1")
        assert art_via_case.status_code == 200
        assert art_via_case.content == preview_bytes

        for changed in (b"x" * len(preview_bytes), preview_bytes[:-1]):
            storage.objects[("fraud-artifacts", "fraud/frd-1/preview.png")] = (changed, "image/png")
            for route in (art_via_fraud.url, art_via_case.url):
                refused = await client.get(route)
                assert refused.status_code == 409
                assert "recorded evidence" in refused.json()["detail"]


async def test_pipeline_cancel_and_case_pipeline_list(
    core_store: Any,
    core_gateway: Any,
    core_storage: Any,
    entitlement_factory: Any,
) -> None:
    app = _build_client_app(core_store, core_gateway, entitlement_factory(("fraud",)), core_storage)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        case_res = await client.post(
            "/v1/cases/with-files",
            data={"case": "{}"},
            files=[("files", ("source.pdf", b"%PDF-1.7\n%%EOF\n", "application/pdf"))],
        )
        assert case_res.status_code == 201
        case_id = case_res.json()["id"]
        started = await client.post("/v1/fraud/scans", data={"case_id": case_id})
        assert started.status_code == 202
        assert started.json()["case_id"] == case_id
        pipe_id = started.json()["id"]

        listed = await client.get(f"/v1/cases/{case_id}/pipelines")
        assert listed.status_code == 200
        assert [p["id"] for p in listed.json()] == [pipe_id]

        cancelled = await client.post(f"/v1/pipelines/{pipe_id}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"
        assert core_gateway.cancelled == ["hatchet-1"]


@pytest.mark.parametrize("path", ["/v1/cases/with-files", "/v1/fraud/scans"])
async def test_storage_outage_cleans_partial_upload_and_allows_retry(
    path: str,
    core_store: Any,
    core_gateway: Any,
    core_storage: Any,
    entitlement_factory: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _build_client_app(core_store, core_gateway, entitlement_factory(("fraud",)), core_storage)
    put = core_storage.put

    async def fail_second(key: str, data: bytes, mime_type: str) -> str:
        if core_storage.objects:
            await put(key, data, mime_type)
            raise StorageUnavailableError from RuntimeError("http://storage.internal/private-key")
        return await put(key, data, mime_type)

    files = [
        ("files", (name, b"%PDF-1.7\n%%EOF", "application/pdf")) for name in ("a.pdf", "b.pdf")
    ]
    scan = path.endswith("/scans")
    data = {} if scan else {"case": "{}"}
    headers = {"Idempotency-Key": "storage-retry"} if scan else {}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        with monkeypatch.context() as patch:
            patch.setattr(core_storage, "put", fail_second)
            response = await client.post(path, data=data, files=files, headers=headers)
        assert response.status_code == 503
        assert int(response.headers["Retry-After"]) > 0
        assert response.json()["detail"] == "Document storage is temporarily unavailable."
        assert "storage.internal" not in response.text
        assert len(core_storage.deleted_keys) == 2
        assert not core_storage.objects
        assert not core_gateway.dispatched
        assert (await client.get("/v1/cases")).json()["total"] == 0
        retry = await client.post(path, data=data, files=files, headers=headers)
        assert retry.status_code == (202 if scan else 201)
        assert len(core_gateway.dispatched) == int(scan)


async def test_upload_rejects_tiff_and_cleans_s3_on_db_error(
    core_store: Any,
    core_gateway: Any,
    core_storage: Any,
    entitlement_factory: Any,
) -> None:
    storage = core_storage
    app = _build_client_app(core_store, core_gateway, entitlement_factory(("fraud",)), storage)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tiff_res = await client.post(
            "/v1/cases/with-files",
            data={"case": "{}"},
            files=[("files", ("scan.tiff", b"II*\x00rest", "image/tiff"))],
        )
        assert tiff_res.status_code == 415

    class _FailingStore:
        async def create_case(self, **_kwargs: Any) -> Any:
            raise RuntimeError("db unavailable")

    with pytest.raises(RuntimeError, match="db unavailable"):
        await app_cases.create_case(
            _FailingStore(),  # type: ignore[arg-type]
            actor_sub="alice",
            account_id=None,
            request=CreateCaseRequest(),
            uploads=(app_cases.SourceUpload("doc.pdf", b"%PDF-1.7\n", "application/pdf"),),
            storage=storage,
        )
    assert len(storage.deleted_keys) == 1
    assert storage.objects == {}


async def test_a_run_finished_without_review_completes_its_case(
    core_store: Any,
    core_gateway: Any,
    core_storage: Any,
    entitlement_factory: Any,
) -> None:
    """A case whose run ends with no review to decide reads Completed, and In progress on a rerun."""
    app = _build_client_app(core_store, core_gateway, entitlement_factory(("fraud",)), core_storage)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        case_res = await client.post(
            "/v1/cases/with-files",
            data={"case": "{}"},
            files=[("files", ("source.pdf", b"%PDF-1.7\n%%EOF\n", "application/pdf"))],
        )
        case_id = case_res.json()["id"]
        pipe_id = (await client.post("/v1/fraud/scans", data={"case_id": case_id})).json()["id"]
        await core_store.set_pipeline_status(pipe_id, "running")
        assert (await client.get(f"/v1/cases/{case_id}")).json()["status"] == "in_progress"

        await core_store.set_pipeline_status(pipe_id, "done")
        assert (await client.get(f"/v1/cases/{case_id}")).json()["status"] == "completed"

        rerun = (await client.post("/v1/fraud/scans", data={"case_id": case_id})).json()["id"]
        await core_store.set_pipeline_status(rerun, "running")
        assert (await client.get(f"/v1/cases/{case_id}")).json()["status"] == "in_progress"


async def test_cancelling_a_run_closes_its_open_review(
    core_store: Any,
    core_gateway: Any,
    core_storage: Any,
    entitlement_factory: Any,
) -> None:
    """A cancelled run's review can't be signed later, and its case is open again (F-022)."""
    app = _build_client_app(core_store, core_gateway, entitlement_factory(("fraud",)), core_storage)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        case_res = await client.post(
            "/v1/cases/with-files",
            data={"case": "{}"},
            files=[("files", ("source.pdf", b"%PDF-1.7\n%%EOF\n", "application/pdf"))],
        )
        case_id = case_res.json()["id"]
        pipe_id = (await client.post("/v1/fraud/scans", data={"case_id": case_id})).json()["id"]
        task = await client.post("/v1/approvals", json={"case_id": case_id, "stage_name": "gate"})
        assert task.status_code == 201
        task_id = task.json()["id"]
        await core_store.set_pipeline_status(
            pipe_id, "waiting_approval", latest_approval_id=task_id
        )
        assert (await client.get(f"/v1/cases/{case_id}")).json()["status"] == "waiting_maker"

        assert (await client.post(f"/v1/pipelines/{pipe_id}/cancel")).status_code == 200

        review = (await client.get(f"/v1/approvals/{task_id}")).json()
        assert review["status"] == "cancelled"
        assert (await client.get(f"/v1/cases/{case_id}")).json()["status"] == "open"
        made = await client.post(f"/v1/approvals/{task_id}/make", json={"note": "too late"})
        assert made.status_code == 409
        waiting = await client.get("/v1/approvals", params={"status": "waiting_maker"})
        assert task_id not in [t["id"] for t in waiting.json()["items"]]
