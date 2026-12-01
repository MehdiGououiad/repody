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


@pytest.mark.parametrize("pool", ["fraud-cpu", "all"])
def test_worker_registers_fraud_cpu_tasks(
    monkeypatch: pytest.MonkeyPatch,
    pool: str,
) -> None:
    client = Mock()
    client.task.side_effect = lambda **options: lambda _task: options["name"]
    workflows = {name: Mock(name=name) for name in (FRAUD_SCAN_WORKFLOW, FRAUD_SCAN_UPKEEP)}
    client.workflow.side_effect = lambda **options: workflows[options["name"]]
    settings = SimpleNamespace(worker_pool=pool, worker_concurrency=2)
    monkeypatch.setattr(worker, "hatchet", lambda: client)
    monkeypatch.setattr(worker, "get_settings", lambda: settings)

    worker.main()

    config = client.worker.call_args.kwargs
    assert config["labels"] == {"pool": "fraud", "accelerator": "cpu"}
    expected = {FRAUD_PRE_CHECK_TASK, FRAUD_POST_VERIFY_TASK} | set(workflows.values())
    assert set(config["workflows"]) == expected
    assert config["lifespan"] is worker.lifespan
    task_options = {call.kwargs["name"]: call.kwargs for call in client.task.call_args_list}
    expected_labels = [
        DesiredWorkerLabel(key="pool", value="fraud", required=True),
        DesiredWorkerLabel(key="accelerator", value="cpu", required=True),
    ]
    assert task_options[FRAUD_PRE_CHECK_TASK]["desired_worker_labels"] == expected_labels
    assert task_options[FRAUD_POST_VERIFY_TASK]["desired_worker_labels"] == expected_labels
    client.worker.return_value.start.assert_called_once_with()


async def test_worker_lifespan_disposes_database(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = SimpleNamespace(dispose=AsyncMock())
    monkeypatch.setattr(worker.db, "get_engine", lambda: engine)

    lifecycle = worker.lifespan()
    await anext(lifecycle)
    engine.dispose.assert_not_awaited()
    with pytest.raises(StopAsyncIteration):
        await anext(lifecycle)

    engine.dispose.assert_awaited_once_with()
