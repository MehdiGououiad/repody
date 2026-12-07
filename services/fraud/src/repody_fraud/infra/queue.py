"""Hatchet task constants and client factory for ``repody_fraud``."""

from functools import cache

from hatchet_sdk import Hatchet

from repody_common.contracts import (
    FRAUD_INSPECT_FILE_TASK as FRAUD_INSPECT_FILE_TASK,
)


@cache
def hatchet() -> Hatchet:
    """Return cached Hatchet client (reads ``HATCHET_CLIENT_*`` on first use)."""
    return Hatchet()
