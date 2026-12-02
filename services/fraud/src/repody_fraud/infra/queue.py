"""Hatchet task constants and client factory for ``repody_fraud``."""

from functools import cache

from hatchet_sdk import Hatchet
from hatchet_sdk.exceptions import IdempotencyCollisionError

from repody_common.contracts import (
    FRAUD_POST_VERIFY_TASK as FRAUD_POST_VERIFY_TASK,
)
from repody_common.contracts import (
    FRAUD_PRE_CHECK_TASK as FRAUD_PRE_CHECK_TASK,
)
from repody_common.contracts import (
    FRAUD_SCAN_TASK as FRAUD_SCAN_TASK,
)
from repody_fraud.schemas.jobs import ScanTaskInput

FRAUD_SCAN_WORKFLOW = "fraud.scan"
FRAUD_SCAN_UPKEEP = "fraud.scan_upkeep"


@cache
def hatchet() -> Hatchet:
    """Return cached Hatchet client (reads ``HATCHET_CLIENT_*`` on first use)."""
    return Hatchet()


async def dispatch_scan(client: Hatchet, payload: ScanTaskInput) -> str:
    stub = client.stubs.task(name=FRAUD_SCAN_WORKFLOW, input_validator=ScanTaskInput)
    try:
        ref = await stub.aio_run(payload, wait_for_result=False)
    except IdempotencyCollisionError as exc:
        return exc.existing_run_external_id
    return ref.workflow_run_id
