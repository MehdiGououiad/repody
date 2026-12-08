from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from hatchet_sdk import DesiredWorkerLabel, WorkerLabel

from repody_fraud import worker
from repody_fraud.infra.queue import FRAUD_INSPECT_FILE_TASK


def test_worker_registers_single_fraud_inspect_file_task(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Mock()
    client.task.side_effect = lambda **options: lambda _task: options["name"]
    obs_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
    settings = SimpleNamespace(
        deployment_environment="staging",
        log_json=True,
        debug=False,
        worker_concurrency=3,
        max_runs_per_account=4,
    )
    monkeypatch.setattr(worker, "hatchet", lambda: client)
    monkeypatch.setattr(worker, "get_settings", lambda: settings)
    monkeypatch.setattr(
        worker, "setup_observability", lambda *args, **kwargs: obs_calls.append((args, kwargs))
    )

    worker.main()

    assert len(obs_calls) == 1
    assert obs_calls[0][0] == ("staging",)
    assert obs_calls[0][1]["log_json"] is True
    config = client.worker.call_args.kwargs
    assert config["labels"] == [WorkerLabel(key="pool", value="fraud")]
    assert config["slots"] == 3
    assert config["lifespan"] is worker.lifespan
    assert config["workflows"] == [FRAUD_INSPECT_FILE_TASK]
    task_options = {call.kwargs["name"]: call.kwargs for call in client.task.call_args_list}
    expected_labels = [DesiredWorkerLabel(key="pool", value="fraud", required=True)]
    assert task_options[FRAUD_INSPECT_FILE_TASK]["desired_worker_labels"] == expected_labels
    assert task_options[FRAUD_INSPECT_FILE_TASK]["concurrency"][0].max_runs == 4
    client.worker.return_value.start.assert_called_once_with()
