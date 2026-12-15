"""Cancel a Hatchet run together with the runs it started.

Cancelling a run leaves its children running. Hatchet copies a run's additional metadata to every
run it starts, at any depth, and can cancel runs by metadata
(https://docs.hatchet.run/v1/bulk-retries-and-cancellations.md): one label, unique to each dispatch,
reaches them all.
"""

from uuid import uuid4

from hatchet_sdk import BulkCancelReplayOptions, RunFilter
from hatchet_sdk.features.runs import RunsClient

_LABEL = "repody_dispatch"


def dispatch_label() -> dict[str, str]:
    """The additional metadata to start a run with."""
    return {_LABEL: uuid4().hex}


async def cancel_started_runs(runs: RunsClient, run_id: str) -> None:
    """Cancel whatever a run started and is still queued or running. Safe to repeat."""
    run = (await runs.aio_get(run_id)).run
    label = (run.additional_metadata or {}).get(_LABEL)
    if label is None:  # dispatched before runs were labelled
        return
    await runs.aio_bulk_cancel(
        BulkCancelReplayOptions(
            filters=RunFilter(
                since=run.created_at or run.metadata.created_at,
                additional_metadata={_LABEL: str(label)},
            )
        )
    )
