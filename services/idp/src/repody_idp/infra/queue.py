"""Hatchet task constants and client factory for ``repody_idp``."""

from functools import cache

from hatchet_sdk import Hatchet

from repody_common.contracts import (
    IDP_EXTRACT_DOCUMENT_TASK as IDP_EXTRACT_DOCUMENT_TASK,
)


@cache
def hatchet() -> Hatchet:
    """Return cached Hatchet client (reads ``HATCHET_CLIENT_*`` on first use)."""
    return Hatchet()
