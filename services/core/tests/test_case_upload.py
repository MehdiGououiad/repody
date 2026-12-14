"""Exercise FastAPI's multipart limits on the case upload entry point."""

import asyncio
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from repody_common.storage import StorageUnavailableError
from repody_core.api.cases import MAX_MULTIPART_BODY_BYTES
from repody_core.api.deps import (
    get_case_storage,
    get_dispatcher,
    get_entitlement_provider,
    get_store,
    optional_user,
)
from repody_core.app import cases
from repody_core.domain.errors import CommitUnconfirmedError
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


async def test_case_retries_scope_key_to_account_and_actor(core_store: Any) -> None:
    app = create_app()
    app.dependency_overrides[get_store] = lambda: core_store
    headers = {"Idempotency-Key": "same-key"}
    ids = set()
    app.dependency_overrides[optional_user] = lambda: actor
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for subject, tenant in [("maker", "a"), ("other", "a"), ("maker", "b")]:
            actor = CoreUser(subject=subject, roles=frozenset({"operator"}), client=tenant)
            first = await client.post("/v1/cases", json={}, headers=headers)
            assert first.status_code == 201
            ids.add(first.json()["id"])
            again = await client.post("/v1/cases", json={}, headers=headers)
            assert again.json() == first.json()
        assert len(ids) == 3
        changed = await client.post("/v1/cases", json={"external_ref": "changed"}, headers=headers)
        assert changed.status_code == 422
        blank = await client.post("/v1/cases", json={}, headers={"Idempotency-Key": " "})
        assert blank.status_code == 422
        for _ in range(2):
            new = await client.post("/v1/cases", json={})
            ids.add(new.json()["id"])
        assert len(ids) == 5


async def test_concurrent_case_uploads_keep_only_winning_source(
    db_session: Any, core_storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app()
    app.dependency_overrides[optional_user] = lambda: CoreUser(
        subject="maker", roles=frozenset({"operator"}), client="tenant-a"
    )
    app.dependency_overrides[get_case_storage] = lambda: core_storage
    barrier = asyncio.Barrier(2)
    put = core_storage.put

    async def simultaneous_put(key: str, data: bytes, mime_type: str) -> str:
        await barrier.wait()
        return await put(key, data, mime_type)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:

        async def upload(content: bytes = b"%PDF-1.7"):
            return await client.post(
                "/v1/cases/with-files",
                headers={"Idempotency-Key": "race"},
                data={"case": "{}"},
                files={"files": ("a.pdf", content, "application/pdf")},
            )

        with monkeypatch.context() as patch:
            patch.setattr(core_storage, "put", simultaneous_put)
            async with asyncio.timeout(10):
                first, second = await asyncio.gather(upload(), upload())
        assert first.status_code == second.status_code == 201
        assert first.json() == second.json() == (await upload()).json()
        assert (await upload(b"%PDF-1.6")).status_code == 422
        assert (await client.get("/v1/cases")).json()["total"] == 1
        assert len(core_storage.deleted_keys) == 1
        assert len(core_storage.objects) == 1
        assert first.json()["id"] in next(iter(core_storage.objects))[1]


async def test_lost_commit_confirmation_preserves_source(
    db_session: Any, core_store: Any, core_storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit = db_session.commit

    async def lose_confirmation() -> None:
        await commit()
        raise ConnectionError

    async def submit():
        return await cases.create_case(
            core_store,
            actor_sub="maker",
            account_id="a",
            request=CreateCaseRequest(),
            uploads=(cases.SourceUpload("a.pdf", b"%PDF-", "application/pdf"),),
            storage=core_storage,
            idempotency_key="lost",
        )

    with monkeypatch.context() as patch:
        patch.setattr(db_session, "commit", lose_confirmation)
        with pytest.raises(CommitUnconfirmedError):
            await submit()
    recovered = await submit()
    assert len(core_storage.objects) == 1
    assert recovered.id in next(iter(core_storage.objects))[1]
    assert not core_storage.deleted_keys


async def test_cancelled_upload_removes_attempted_sources(
    core_store: Any, core_storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    put = core_storage.put

    async def cancel_after_write(key: str, data: bytes, mime_type: str) -> str:
        bucket = await put(key, data, mime_type)
        if len(core_storage.objects) == 2:
            raise asyncio.CancelledError
        return bucket

    monkeypatch.setattr(core_storage, "put", cancel_after_write)
    request = CreateCaseRequest()
    uploads = tuple(
        cases.SourceUpload(name, b"%PDF-", "application/pdf") for name in ("a.pdf", "b.pdf")
    )
    with pytest.raises(asyncio.CancelledError):
        await cases.create_case(
            core_store,
            actor_sub="maker",
            account_id="a",
            request=request,
            uploads=uploads,
            storage=core_storage,
        )
    assert len(core_storage.deleted_keys) == 2
    assert not core_storage.objects


async def test_storage_outage_mid_batch_cleans_up_attempted_keys_even_when_one_delete_fails(
    core_store: Any, core_storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    put = core_storage.put
    delete = core_storage.delete
    delete_attempts: list[str] = []

    async def fail_second_put(key: str, data: bytes, mime_type: str) -> str:
        if len(core_storage.objects) == 1:
            raise StorageUnavailableError
        return await put(key, data, mime_type)

    async def fail_first_delete(key: str) -> None:
        delete_attempts.append(key)
        if len(delete_attempts) == 1:
            raise StorageUnavailableError
        await delete(key)

    monkeypatch.setattr(core_storage, "put", fail_second_put)
    monkeypatch.setattr(core_storage, "delete", fail_first_delete)
    uploads = tuple(
        cases.SourceUpload(name, b"%PDF-", "application/pdf") for name in ("a.pdf", "b.pdf")
    )
    with pytest.raises(StorageUnavailableError):
        await cases.create_case(
            core_store,
            actor_sub="maker",
            account_id="a",
            request=CreateCaseRequest(),
            uploads=uploads,
            storage=core_storage,
        )
    # Best-effort cleanup attempted both keys despite the first delete failing.
    assert len(delete_attempts) == 2
    assert len(core_storage.deleted_keys) == 1


async def test_db_failure_after_upload_cleans_up_remaining_keys_when_one_delete_fails(
    core_store: Any, core_storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    delete = core_storage.delete
    delete_attempts: list[str] = []

    async def fail_db_write(**_kwargs: Any) -> Any:
        raise RuntimeError("transient db write error")

    async def fail_first_delete(key: str) -> None:
        delete_attempts.append(key)
        if len(delete_attempts) == 1:
            raise StorageUnavailableError
        await delete(key)

    monkeypatch.setattr(core_store, "create_case", fail_db_write)
    monkeypatch.setattr(core_storage, "delete", fail_first_delete)
    uploads = tuple(
        cases.SourceUpload(name, b"%PDF-", "application/pdf") for name in ("a.pdf", "b.pdf")
    )
    with pytest.raises(RuntimeError, match="transient db write error"):
        await cases.create_case(
            core_store,
            actor_sub="maker",
            account_id="a",
            request=CreateCaseRequest(),
            uploads=uploads,
            storage=core_storage,
        )
    assert len(delete_attempts) == 2
    assert len(core_storage.deleted_keys) == 1


async def test_lost_pipeline_commit_confirmation_preserves_uploaded_sources(
    db_session: Any,
    core_store: Any,
    core_storage: Any,
    core_gateway: Any,
    entitlement_factory: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from repody_core.app import workflow_runs
    from repody_core.schemas.pipelines import FourEyesGateStage, LaunchPipelineRequest

    commit = db_session.commit

    async def lose_confirmation() -> None:
        await commit()
        raise ConnectionError

    entitlements = entitlement_factory(("idp", "fraud"))
    uploads = (cases.SourceUpload("a.pdf", b"%PDF-", "application/pdf"),)
    request = LaunchPipelineRequest(stages=[FourEyesGateStage()])
    monkeypatch.setattr(db_session, "commit", lose_confirmation)
    with pytest.raises(CommitUnconfirmedError):
        await workflow_runs.launch_pipeline(
            core_store,
            core_gateway,
            entitlements,
            core_storage,
            actor_sub="maker",
            account_id="a",
            is_platform_admin=False,
            uploads=uploads,
            request=request,
            idempotency_key="lost-pipe-commit",
        )
    assert len(core_storage.objects) == 1
    assert not core_storage.deleted_keys
