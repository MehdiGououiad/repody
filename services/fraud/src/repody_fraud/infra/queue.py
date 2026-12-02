"""Hatchet task constants and client factory for ``repody_fraud``."""

from functools import cache

from hatchet_sdk import Hatchet

from repody_common.contracts import (
    FRAUD_POST_VERIFY_TASK as FRAUD_POST_VERIFY_TASK,
)
from repody_common.contracts import (
    FRAUD_PRE_CHECK_TASK as FRAUD_PRE_CHECK_TASK,
)
from repody_common.contracts import (
    FRAUD_SCAN_TASK as FRAUD_SCAN_TASK,
)


@cache
def hatchet() -> Hatchet:
    """Return cached Hatchet client (reads ``HATCHET_CLIENT_*`` on first use)."""
    return Hatchet()
