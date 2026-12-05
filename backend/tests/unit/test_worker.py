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
    IDP_STAGE_TASK,
    CaseRef,
    IdpStageInput,
)

from repody import worker
from repody.app.errors import AppError
from repody.app.stage import StageRunFailedError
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
    assert len(workflows) == 5
    wf_names = [call.kwargs["name"] for call in client.workflow.call_args_list]
    assert wf_names == [RUN_WORKFLOW, MAINTENANCE_WORKFLOW]

    direct_opts = task_options[f"{RUN_WORKFLOW}.process"]
    stage_opts = task_options[IDP_STAGE_TASK]
    assert direct_opts["concurrency"] == stage_opts["concurrency"]
    assert direct_opts["rate_limits"] == stage_opts["rate_limits"]
    assert direct_opts["concurrency"] == task_options[IDP_EXTRACT_DOCUMENT_TASK]["concurrency"]
    assert direct_opts["rate_limits"] == task_options[IDP_EXTRACT_DOCUMENT_TASK]["rate_limits"]
    assert direct_opts["concurrency"] == task_options[IDP_CAPPED_EXTRACT_TASK]["concurrency"]
    assert direct_opts["rate_limits"] == task_options[IDP_CAPPED_EXTRACT_TASK]["rate_limits"]
    assert direct_opts["concurrency"][0].name == "repody-idp-per-client"
    assert direct_opts["concurrency"][0].is_tenant_scoped is True
    assert "!= ''" in direct_opts["concurrency"][0].expression
    assert stage_opts["desired_worker_labels"] == [
        DesiredWorkerLabel(key="pool", value="idp", required=True)
    ]


@pytest.mark.parametrize(
    "error",
    [
        AppError(402, "Insufficient credits"),
        AppError(403, "Forbidden"),
        AppError(404, "Not found"),
        AppError(409, "Not deployed"),
        AppError(413, "Too large"),
        AppError(422, "Invalid"),
        StageRunFailedError("Model failed"),
    ],
)
async def test_extract_and_validate_marks_permanent_errors_non_retryable(
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    client, _, task_fns = _make_stub_hatchet()
    worker.build_workflows(client, Settings(oidc_enabled=False))
    monkeypatch.setattr(worker, "execute_idp_stage", AsyncMock(side_effect=error))

    payload = IdpStageInput(
        case=CaseRef(case_id="c1", account_id="acc1"),
        workflow_id="wf1",
        artifacts=[],
    )
    with pytest.raises(NonRetryableException):
        await task_fns[IDP_STAGE_TASK](payload, Mock())


async def test_extract_and_validate_allows_retry_on_transient_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, task_fns = _make_stub_hatchet()
    worker.build_workflows(client, Settings(oidc_enabled=False))
    monkeypatch.setattr(
        worker,
        "execute_idp_stage",
        AsyncMock(side_effect=AppError(503, "Queue temporarily full")),
    )

    payload = IdpStageInput(
        case=CaseRef(case_id="c1", account_id="acc1"),
        workflow_id="wf1",
        artifacts=[],
    )
    with pytest.raises(AppError) as exc_info:
        await task_fns[IDP_STAGE_TASK](payload, Mock())
    assert exc_info.value.status_code == 503
