from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from hatchet_sdk import DesiredWorkerLabel

from repody_fraud import worker
from repody_fraud.infra.queue import (
    FRAUD_POST_VERIFY_TASK,
    FRAUD_PRE_CHECK_TASK,
    FRAUD_SCAN_UPKEEP,
    FRAUD_SCAN_WORKFLOW,
)


@pytest.mark.parametrize(
    ("pool", "accelerator", "task_names"),
    [
        ("fraud-cpu", "cpu", {FRAUD_PRE_CHECK_TASK, FRAUD_POST_VERIFY_TASK}),
        ("all", "cpu", {FRAUD_PRE_CHECK_TASK, FRAUD_POST_VERIFY_TASK}),
        ("fraud-gpu", "gpu", {FRAUD_POST_VERIFY_TASK}),
    ],
)
def test_worker_registers_eligible_fraud_tasks(
    monkeypatch: pytest.MonkeyPatch,
    pool: str,
    accelerator: str,
    task_names: set[str],
) -> None:
    client = Mock()
    client.task.side_effect = lambda **options: lambda _task: options["name"]
    workflows = {name: Mock(name=name) for name in (FRAUD_SCAN_WORKFLOW, FRAUD_SCAN_UPKEEP)}
    client.workflow.side_effect = lambda **options: workflows[options["name"]]
    settings = SimpleNamespace(model_manifest_path=None, worker_pool=pool, worker_concurrency=2)
    monkeypatch.setattr(worker, "hatchet", lambda: client)
    monkeypatch.setattr(worker, "get_settings", lambda: settings)

    worker.main()

    config = client.worker.call_args.kwargs
    assert config["labels"] == {"pool": "fraud", "accelerator": accelerator}
    expected = task_names | (set(workflows.values()) if accelerator == "cpu" else set())
    assert set(config["workflows"]) == expected
    assert config["lifespan"] is worker.lifespan
    task_options = {call.kwargs["name"]: call.kwargs for call in client.task.call_args_list}
    if FRAUD_PRE_CHECK_TASK in task_names:
        assert task_options[FRAUD_PRE_CHECK_TASK]["desired_worker_labels"] == [
            DesiredWorkerLabel(key="pool", value="fraud", required=True),
            DesiredWorkerLabel(key="accelerator", value="cpu", required=True),
        ]
    assert task_options[FRAUD_POST_VERIFY_TASK]["desired_worker_labels"] == [
        DesiredWorkerLabel(key="pool", value="fraud", required=True),
        DesiredWorkerLabel(key="accelerator", value="gpu", required=False, weight=100),
    ]
    client.worker.return_value.start.assert_called_once_with()


@pytest.mark.parametrize("manifest_path", [None, "/app/models/models.manifest.json"])
async def test_worker_lifespan_manages_models_and_database(
    monkeypatch: pytest.MonkeyPatch, manifest_path: str | None
) -> None:
    settings = SimpleNamespace(model_manifest_path=manifest_path)
    init = Mock()
    reset_detectors = Mock()
    reset_registry = Mock()
    engine = SimpleNamespace(dispose=AsyncMock())
    monkeypatch.setattr(worker, "get_settings", lambda: settings)
    monkeypatch.setattr(worker, "init_model_detectors", init)
    monkeypatch.setattr(worker, "reset_model_detectors", reset_detectors)
    monkeypatch.setattr(worker, "reset_model_registry", reset_registry)
    monkeypatch.setattr(worker.db, "get_engine", lambda: engine)

    lifecycle = worker.lifespan()
    await anext(lifecycle)
    assert init.call_count == int(manifest_path is not None)
    engine.dispose.assert_not_awaited()
    with pytest.raises(StopAsyncIteration):
        await anext(lifecycle)

    reset_detectors.assert_called_once_with()
    reset_registry.assert_called_once_with()
    engine.dispose.assert_awaited_once_with()
