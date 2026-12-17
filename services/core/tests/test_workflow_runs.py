"""Direct integration runs use the same tenant-scoped case and pipeline stores."""

import asyncio
import json
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from repody_core.api.deps import (
    get_case_storage,
    get_dispatcher,
    get_entitlement_provider,
    optional_user,
)
from repody_core.app.ports import CoreStore
from repody_core.infra.auth import CoreUser
from repody_core.main import create_app
from repody_core.settings import get_settings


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
