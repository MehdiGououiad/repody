"""Direct integration runs use the same tenant-scoped case and pipeline stores."""

import asyncio
from typing import Any

from httpx import ASGITransport, AsyncClient

from repody_core.api.deps import (
    get_case_storage,
    get_dispatcher,
    get_entitlement_provider,
    optional_user,
)
from repody_core.infra.auth import CoreUser
from repody_core.main import create_app


async def test_direct_workflow_submission_is_tenant_scoped_atomic_and_idempotent(
    db_session: Any, core_gateway: Any, core_storage: Any, entitlement_factory: Any
) -> None:
    app = create_app()
    actor = CoreUser(subject="integration", roles=frozenset({"operator"}), client="tenant-a")
    entitlements = entitlement_factory(("idp",))
    app.dependency_overrides[optional_user] = lambda: actor
    app.dependency_overrides[get_dispatcher] = lambda: core_gateway
    app.dependency_overrides[get_case_storage] = lambda: core_storage
    app.dependency_overrides[get_entitlement_provider] = lambda: entitlements
    operator = actor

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

        actor = operator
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
        actor = operator
        entitlements = entitlement_factory(("fraud",))
        assert (await client.post(url, data=assignment, files=files)).status_code == 403
