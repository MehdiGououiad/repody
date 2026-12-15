"""Core persists workflow drafts, published snapshots, and tenant ownership."""

from collections.abc import Callable

import pytest
from httpx import ASGITransport, AsyncClient

from repody_common.entitlements import ModuleId
from repody_common.ports import EntitlementProvider
from repody_core.api.deps import get_entitlement_provider, get_store, optional_user
from repody_core.app import workflows
from repody_core.app.ports import WorkflowStore
from repody_core.domain.errors import ConflictError, NotFoundError
from repody_core.infra.auth import CoreUser
from repody_core.main import create_app
from repody_core.schemas.pipelines import IdpWorkflowStageRequest, WorkflowSourceAssignment
from repody_core.schemas.workflows import UpdateWorkflowDraft, WorkflowDraft


async def test_pipeline_uses_published_workflow_until_the_next_publish(
    core_store: WorkflowStore,
) -> None:
    draft = WorkflowDraft.model_validate(
        {
            "name": "Invoices",
            "definition": {"documents": [{"id": "invoice", "markdownExtraction": True}]},
        }
    )
    created = await workflows.create_workflow(
        core_store, draft, account="tenant-a", actor_sub="maker"
    )
    request = IdpWorkflowStageRequest(
        workflow_id=created.id,
        documents=[WorkflowSourceAssignment(artifact_id="invoice-pdf", template_id="invoice")],
    )
    with pytest.raises(ConflictError, match="Publish"):
        await workflows.resolve_workflow_stage(core_store, request, account="tenant-a")

    initial = await workflows.publish_workflow(
        core_store, created.id, expected_revision=1, account="tenant-a", actor_sub="maker"
    )
    repeated = await workflows.publish_workflow(
        core_store, created.id, expected_revision=1, account="tenant-a", actor_sub="maker"
    )
    assert repeated == initial
    changed = UpdateWorkflowDraft.model_validate(
        {
            "name": "Invoices v2",
            "expected_revision": 1,
            "definition": {
                "documents": [
                    {"id": "invoice", "documentType": "Invoice v2", "markdownExtraction": True}
                ]
            },
        }
    )
    await workflows.update_workflow(
        core_store, created.id, changed, account="tenant-a", actor_sub="maker"
    )
    still_initial = await workflows.resolve_workflow_stage(core_store, request, account="tenant-a")
    assert still_initial.workflow_version == 1
    assert still_initial.documents[0].template.document_type == ""

    with pytest.raises(ConflictError, match="Reload"):
        await workflows.publish_workflow(
            core_store, created.id, expected_revision=1, account="tenant-a", actor_sub="maker"
        )
    current = await workflows.publish_workflow(
        core_store, created.id, expected_revision=2, account="tenant-a", actor_sub="maker"
    )
    assert current.version == 2
    assert (
        await core_store.get_workflow_version(created.id, version=1, account="tenant-a")
    ) == initial
    latest = await workflows.resolve_workflow_stage(core_store, request, account="tenant-a")
    assert latest.workflow_version == 2
    assert latest.documents[0].template.document_type == "Invoice v2"

    with pytest.raises(NotFoundError):
        await workflows.resolve_workflow_stage(core_store, request, account="tenant-b")
    with pytest.raises(NotFoundError):
        await workflows.resolve_workflow_stage(core_store, request, account=None)


async def test_workflow_lifecycle_preserves_published_history_and_tenant_scope(
    core_store: WorkflowStore,
    entitlement_factory: Callable[[tuple[ModuleId, ...]], EntitlementProvider],
) -> None:
    app = create_app()
    current_user = CoreUser(subject="operator", roles=frozenset({"operator"}), client="tenant-a")
    app.dependency_overrides[optional_user] = lambda: current_user
    app.dependency_overrides[get_store] = lambda: core_store
    entitlements = entitlement_factory(("idp",))
    app.dependency_overrides[get_entitlement_provider] = lambda: entitlements

    url = "/v1/workflows"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        actor = await client.get("/v1/platform/me")
        assert "case:write" in actor.json()["permissions"]
        rule_check = await client.post(
            f"{url}/check-rules",
            json={
                "rules": [
                    {
                        "id": "check-total",
                        "name": "Check total",
                        "conditions": [
                            {
                                "left": {"kind": "field", "field": "missing_total"},
                                "operator": "EXISTS",
                            }
                        ],
                    }
                ],
            },
        )
        assert rule_check.status_code == 200
        [rule] = rule_check.json()["rules"]
        assert rule["ruleId"] == "check-total"
        assert rule["issues"]
        assert "missing_total" in rule["checks"][0]
        created = await client.post(
            url,
            json={
                "name": "Invoices",
                "definition": {"documents": [{"id": "invoice", "markdownExtraction": True}]},
            },
        )
        assert created.status_code == 201
        workflow = created.json()
        workflow_url = f"{url}/{workflow['id']}"
        maker = current_user
        refused = await client.post(f"{workflow_url}/publish", json={"expected_revision": 1})
        assert refused.status_code == 403
        current_user = CoreUser(subject="admin", roles=frozenset({"admin"}), client="tenant-a")
        published = await client.post(f"{workflow_url}/publish", json={"expected_revision": 1})
        assert published.status_code == 200
        current_user = maker
        oversized = await client.post(f"{workflow_url}/duplicate", json={"name": "a" * 4096})
        assert oversized.status_code == 413
        copy = await client.post(f"{workflow_url}/duplicate", json={"name": "Invoice draft"})
        assert copy.status_code == 201
        draft = copy.json()
        assert draft["id"] != workflow["id"]
        assert draft["name"] == "Invoice draft"
        assert draft["definition"] == workflow["definition"]
        assert draft["published_version"] is None
        assert [item["id"] for item in (await client.get(f"{url}?published_only=true")).json()] == [
            workflow["id"]
        ]
        assert (await client.delete(workflow_url)).status_code == 403

        current_user = CoreUser(subject="other", roles=frozenset({"admin"}), client="tenant-b")
        assert (await client.delete(workflow_url)).status_code == 404
        assert (await client.get(f"{workflow_url}/versions/1")).status_code == 404

        current_user = CoreUser(subject="platform", roles=frozenset({"platform_admin"}))
        assert [item["id"] for item in (await client.get(f"{url}?published_only=true")).json()] == [
            workflow["id"]
        ]
        new_case_workflows = await client.get(f"{url}?published_only=true&for_new_case=true")
        assert new_case_workflows.json() == []

        current_user = CoreUser(subject="admin", roles=frozenset({"admin"}), client="tenant-a")
        new_case_workflows = await client.get(f"{url}?published_only=true&for_new_case=true")
        assert [item["id"] for item in new_case_workflows.json()] == [workflow["id"]]
        edited = await client.put(
            f"{workflow_url}/draft",
            json={
                "name": "Future version",
                "expected_revision": 1,
                "definition": workflow["definition"],
            },
        )
        assert edited.status_code == 200
        assert edited.json()["unpublished_changes"] is True
        assert [item["unpublished_changes"] for item in (await client.get(url)).json()].count(
            True
        ) == 1
        republished = await client.post(f"{workflow_url}/publish", json={"expected_revision": 2})
        assert republished.status_code == 200
        assert (await client.get(workflow_url)).json()["unpublished_changes"] is False
        versions = (await client.get(f"{workflow_url}/versions")).json()
        assert [(item["version"], item["name"]) for item in versions] == [
            (2, "Future version"),
            (1, "Invoices"),
        ]
        assert "definition" not in versions[0]
        available = (await client.get(f"{url}?published_only=true&for_new_case=true")).json()
        assert [item["name"] for item in available] == ["Future version"]
        archived = await client.delete(workflow_url)
        assert archived.status_code == 204
        assert archived.content == b""
        assert (await client.get(workflow_url)).status_code == 404
        assert (await client.get(f"{url}?published_only=true")).json() == []
        assert (await client.get(f"{workflow_url}/versions/1")).json() == published.json()

    request = IdpWorkflowStageRequest(
        workflow_id=workflow["id"],
        workflow_version=1,
        documents=[WorkflowSourceAssignment(artifact_id="source-1", template_id="invoice")],
    )
    with pytest.raises(NotFoundError):
        await workflows.resolve_workflow_stage(core_store, request, account="tenant-a")
