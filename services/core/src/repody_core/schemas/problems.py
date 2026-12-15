"""The body of every failed call."""

from typing import Any

from pydantic import BaseModel

from repody_core.domain.errors import ErrorCode


class ProblemDetails(BaseModel):
    """RFC 9457 Problem Details. ``code`` and its ``params`` let an app word the failure itself."""

    type: str
    title: str
    status: int
    detail: str | list[dict[str, Any]]
    code: ErrorCode | None = None
    params: dict[str, str | int] | None = None
