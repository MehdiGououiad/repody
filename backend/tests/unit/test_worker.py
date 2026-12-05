"""Unit tests for IDP Hatchet worker registration, shared limits, and retry classification."""

from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from hatchet_sdk import DesiredWorkerLabel
from hatchet_sdk.exceptions import NonRetryableException
from repody_common.contracts import (
    IDP_CAPPED_EXTRACT_TASK,
    IDP_EXTRACT_DOCUMENT_TASK,
    ArtifactRef,
    IdpExtractDocumentInput,
)
from repody_common.document_templates import DocumentDef

from repody import idp_tasks, worker
from repody.app.errors import AppError
from repody.infra.queue import MAINTENANCE_WORKFLOW, RUN_WORKFLOW
from repody.settings import Settings


def _make_stub_hatchet() -> tuple[Mock, dict[str, dict[str, Any]], dict[str, Callable[..., Any]]]:
    client = Mock()
    task_options: dict[str, dict[str, Any]] = {}
    task_fns: dict[str, Callable[..., Any]] = {}

    def make_workflow(name: str, **_kwargs: Any) -> Mock:
        wf = Mock(name=name)

        def wf_task(**opts: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
            def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
                task_options[f"{name}.{fn.__name__}"] = opts
                task_fns[f"{name}.{fn.__name__}"] = fn
                return fn

            return decorator

        wf.task.side_effect = wf_task
        wf.on_failure_task.side_effect = lambda **_opts: lambda fn: fn
        return wf

    def standalone_task(**opts: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            task_options[opts["name"]] = opts
            task_fns[opts["name"]] = fn
            return fn

        return decorator

    client.workflow.side_effect = make_workflow
    client.task.side_effect = standalone_task
    return client, task_options, task_fns


def test_build_workflows_shares_account_concurrency_and_rate_limits() -> None:
    client, task_options, _ = _make_stub_hatchet()
    cfg = Settings(
        oidc_enabled=False,
        runs_in_progress_per_client=3,
        runs_per_minute_per_client=12,
    )

    workflows = worker.build_workflows(client, cfg)
    assert len(workflows) == 4
    wf_names = [call.kwargs["name"] for call in client.workflow.call_args_list]
    assert wf_names == [RUN_WORKFLOW, MAINTENANCE_WORKFLOW]

    direct_opts = task_options[f"{RUN_WORKFLOW}.process"]
    assert direct_opts["concurrency"] == task_options[IDP_EXTRACT_DOCUMENT_TASK]["concurrency"]
    assert direct_opts["rate_limits"] == task_options[IDP_EXTRACT_DOCUMENT_TASK]["rate_limits"]
    assert direct_opts["concurrency"] == task_options[IDP_CAPPED_EXTRACT_TASK]["concurrency"]
    assert direct_opts["rate_limits"] == task_options[IDP_CAPPED_EXTRACT_TASK]["rate_limits"]
    assert direct_opts["concurrency"][0].name == "repody-idp-per-client"
    assert direct_opts["concurrency"][0].is_tenant_scoped is True
    assert "!= ''" in direct_opts["concurrency"][0].expression
    assert task_options[IDP_EXTRACT_DOCUMENT_TASK]["desired_worker_labels"] == [
        DesiredWorkerLabel(key="pool", value="idp", required=True)
    ]


@pytest.mark.parametrize("status_code", [402, 403, 404, 409, 413, 422, 503])
async def test_document_extraction_classifies_retryable_errors(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
) -> None:
    client, _, task_fns = _make_stub_hatchet()
    worker.build_workflows(client, Settings(oidc_enabled=False))
    error = AppError(status_code, "Document extraction failed")
    monkeypatch.setattr(idp_tasks, "extract_source_document", AsyncMock(side_effect=error))
    payload = IdpExtractDocumentInput(
        account_id="acc1",
        source=ArtifactRef(
            artifact_id="source",
            module="core",
            kind="source_document",
            storage_key="source.pdf",
            sha256="0" * 64,
            mime_type="application/pdf",
            byte_size=100,
        ),
        template=DocumentDef(id="letter", document_type="Letter", markdown_extraction=True),
    )
    if status_code == 503:
        with pytest.raises(AppError) as exc_info:
            await task_fns[IDP_EXTRACT_DOCUMENT_TASK](payload, Mock())
        assert exc_info.value is error
    else:
        with pytest.raises(NonRetryableException):
            await task_fns[IDP_EXTRACT_DOCUMENT_TASK](payload, Mock())
